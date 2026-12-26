"""The backup of a running server, a wipe, a restore, and the server again: what its clients
had is there and works."""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Awaitable, Callable
from pathlib import Path

import asyncpg
import pytest

from singletree.config import ServerConfig
from singletree.events import RunCompleted, ToolCompleted, ToolRequested, WorkspaceSnapshotted

from .stack import (
    WAIT_FOR_GO,
    Client,
    ServerProcess,
    config_for,
    free_port,
    holds,
    of,
    run_command,
    seq_of,
    serving,
    tool,
)

Start = Callable[[ServerConfig], Awaitable[ServerProcess]]


async def wipe_sqlite(config: ServerConfig) -> None:
    database = Path(config.database_url.removeprefix("sqlite:///"))
    for file in await asyncio.to_thread(lambda: list(database.parent.glob(f"{database.name}*"))):
        file.unlink()


async def wipe_postgres(config: ServerConfig) -> None:
    conn = await asyncpg.connect(config.database_url)
    try:
        schema = await conn.fetchval("SELECT current_schema()")
        await conn.execute(f"DROP SCHEMA {schema} CASCADE; CREATE SCHEMA {schema}")
    finally:
        await conn.close()


async def comes_back_after_a_wipe(
    config: ServerConfig, wipe_database: Callable[[ServerConfig], Awaitable[None]], backup: Path
) -> None:
    async with serving(config) as server:
        secret = await server.key("acme")
        async with Client(server.url, secret) as client:
            session = await client.create_session()
            await client.ask(session, tool("write_file", path="f.txt", content="version 1\n"))
            log = await client.ask(session, tool("run", command="echo version 2 > f.txt; echo ok"))
            first_end = seq_of(log, of(log, RunCompleted)[0])
            older, newer = (s.snapshot_id for s in of(log, WorkspaceSnapshotted))
            forked = await client.http.post(
                f"/v1/sessions/{session}/fork", json={"at_seq": first_end}
            )
            fork = forked.json()["id"]
            fork_log = await client.ask(fork, tool("write_file", path="g.txt", content="fork\n"))
            asked = {
                "sessions": "/v1/sessions",
                "family": f"/v1/sessions/{fork}/family",
                "files": f"/v1/sessions/{session}/files",
                "then": f"/v1/sessions/{session}/files?snapshot={older}",
                "diff": f"/v1/sessions/{session}/diff?from={older}&to={newer}",
            }
            before = {name: (await client.http.get(path)).json() for name, path in asked.items()}
            assert before["diff"] == {"changes": [{"path": "f.txt", "change": "modified"}]}

            said = await run_command(config, "backup", str(backup))

            assert f"backed up to {backup}" in said
            assert "sessions 2" in said
            # What comes after the backup is not in it.
            await client.ask(session, tool("write_file", path="late.txt", content="late\n"))

    await wipe_database(config)
    await asyncio.to_thread(shutil.rmtree, config.sandbox.root)
    await run_command(config, "restore", str(backup))

    async with (
        serving(config) as server,
        Client(server.url, secret) as client,
        Client(server.url, "st_not-a-key") as stranger,
    ):
        assert (await stranger.http.get("/v1/sessions")).status_code == 401
        after = {name: (await client.http.get(path)).json() for name, path in asked.items()}
        assert after == before
        assert await client.replays(session) == log
        assert await client.replays(fork) == fork_log
        assert (await client.file(session, "f.txt")).content == b"version 2\n"
        assert (await client.file(session, "f.txt", snapshot=older)).content == b"version 1\n"
        assert (await client.file(fork, "g.txt")).content == b"fork\n"
        assert (await client.file(session, "late.txt")).status_code == 404

        created = await client.http.post(f"/v1/sessions/{session}/fork", json={"at_seq": first_end})
        assert created.status_code == 201, created.text
        assert (await client.file(created.json()["id"], "f.txt")).content == b"version 1\n"

        events = await client.ask(session, tool("read_file", path="f.txt"))
        assert "version 2" in of(events, ToolCompleted)[-1].output
        await client.replays(session)


async def test_a_wiped_server_on_sqlite_comes_back_from_its_backup(tmp_path: Path) -> None:
    config = config_for(tmp_path / "server", auth="api_key")
    await comes_back_after_a_wipe(config, wipe_sqlite, tmp_path / "backup")


@pytest.mark.postgres
async def test_a_wiped_server_on_postgresql_comes_back_from_its_backup(
    tmp_path: Path, postgres_url: str
) -> None:
    config = config_for(tmp_path / "server", auth="api_key", database_url=postgres_url)
    await comes_back_after_a_wipe(config, wipe_postgres, tmp_path / "backup")


async def test_a_run_that_was_going_on_during_the_backup_ends_after_the_restore_as_after_a_crash(
    tmp_path: Path, start: Start
) -> None:
    config = config_for(tmp_path / "server", port=free_port(), lease_s=3)
    server = await start(config)
    async with Client(server.url) as client:
        session = await client.create_session()
        command = tool("run", command=f"echo line >> log.txt; {WAIT_FOR_GO}")
        await client.say(session, command)
        await holds(server.workspace(session) / "log.txt", "line\n")

        await run_command(config, "backup", str(tmp_path / "backup"))

        await asyncio.to_thread((server.workspace(session) / "go").touch)
        await client.finished(session)
    await server.kill()
    await wipe_sqlite(config)
    await asyncio.to_thread(shutil.rmtree, config.sandbox.root)
    await run_command(config, "restore", str(tmp_path / "backup"))

    await server.start()
    async with Client(server.url) as client:
        events = await client.finished(session)

    (requested,) = [r for r in of(events, ToolRequested) if r.origin == "model"]
    (result,) = [c for c in of(events, ToolCompleted) if c.call_id == requested.call.call_id]
    assert result.error is not None
    assert result.error.kind == "interrupted"
    assert of(events, RunCompleted)[0].status == "completed"
    log = server.workspace(session) / "log.txt"
    assert await asyncio.to_thread(log.read_text) == "line\n"  # not run a second time

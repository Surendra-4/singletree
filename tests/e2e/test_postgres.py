"""Several processes on one PostgreSQL database, and what PostgreSQL does to stored JSON."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

import pytest

from singletree.config import ServerConfig
from singletree.events import (
    Event,
    ModelCompleted,
    RunCompleted,
    RunStarted,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
)

from .stack import (
    WAIT_FOR_GO,
    Client,
    ServerProcess,
    config_for,
    eventually,
    free_port,
    holds,
    of,
    serving,
    tool,
)

pytestmark = pytest.mark.postgres

Start = Callable[[ServerConfig], Awaitable[ServerProcess]]

APPEND = "echo line >> log.txt"


@pytest.fixture
def start(postgres_url: str, start: Start) -> Start:
    """The same `start`, set up after the database: pytest then kills the processes before it
    drops the schema they are connected to."""
    return start


def process_config(directory: Path, database_url: str, role: str) -> ServerConfig:
    return config_for(directory, database_url=database_url, role=role, port=free_port(), lease_s=3)


def command_starts(events: list[Event]) -> list[int]:
    """The attempts at the one command the model asked for."""
    (command,) = [r for r in of(events, ToolRequested) if r.origin == "model"]
    return [s.attempt for s in of(events, ToolStarted) if s.call_id == command.call.call_id]


async def test_a_session_kept_in_postgresql_replays_identically(
    tmp_path: Path, postgres_url: str
) -> None:
    async with (
        serving(config_for(tmp_path, database_url=postgres_url)) as server,
        Client(server.url) as client,
    ):
        session_id = await client.create_session()
        # PostgreSQL hands the keys of a stored JSON object back in an order of its own
        # ("path" before "content"), and the next request shows the model these arguments.
        await client.ask(session_id, '!tool write_file {"content": "x\\n", "path": "a.txt"}')
        await client.ask(session_id, "!say thanks")

        await client.replays(session_id)


async def test_a_message_posted_to_the_api_process_is_driven_by_the_worker_process(
    tmp_path: Path, start: Start, postgres_url: str
) -> None:
    api = await start(process_config(tmp_path, postgres_url, "api"))
    async with Client(api.url) as client:
        session_id = await client.create_session()
        async with client.stream(session_id) as stream:
            await client.say(session_id, tool("write_file", path="a.txt", content="A\n"))
            assert await client.status(session_id) == "queued"  # the API process drives nothing

            worker = await start(process_config(tmp_path, postgres_url, "worker"))
            completed = await stream.until(RunCompleted)

        assert completed.status == "completed"
        assert stream.events == await client.replays(session_id)
        # The answer's text was streamed by the worker and reached this reader through the API.
        assert stream.text() == of(stream.events, ModelCompleted)[-1].text == completed.final_text
        assert (await client.file(session_id, "a.txt")).content == b"A\n"
    async with Client(worker.url) as at_worker:
        assert (await at_worker.http.get("/healthz")).status_code == 200
        assert (await at_worker.http.get("/v1/sessions")).status_code == 404


async def test_with_two_workers_every_session_is_driven_once(
    tmp_path: Path, start: Start, postgres_url: str
) -> None:
    api = await start(process_config(tmp_path, postgres_url, "api"))
    for _ in range(2):
        await start(process_config(tmp_path, postgres_url, "worker"))
    async with Client(api.url) as client:
        sessions = [await client.create_session() for _ in range(8)]
        await asyncio.gather(*(client.say(s, tool("run", command=APPEND)) for s in sessions))
        logs = await asyncio.gather(*(client.finished(s) for s in sessions))

    for session_id, events in zip(sessions, logs, strict=True):
        assert len(of(events, RunStarted)) == 1
        assert command_starts(events) == [1]
        assert of(events, RunCompleted)[0].final_text == "Done. The tool returned: exit code 0"
        assert await asyncio.to_thread((api.workspace(session_id) / "log.txt").read_text) == (
            "line\n"
        )


async def test_another_worker_finishes_the_session_of_a_worker_that_was_killed(
    tmp_path: Path, start: Start, postgres_url: str
) -> None:
    api = await start(process_config(tmp_path, postgres_url, "api"))
    holder = await start(process_config(tmp_path, postgres_url, "worker"))
    async with Client(api.url) as client:
        session_id = await client.create_session()
        async with client.stream(session_id) as stream:
            await client.say(session_id, tool("run", command=f"{APPEND}; {WAIT_FOR_GO}"))
            command = await stream.until(ToolRequested, lambda r: r.origin == "model")
            await stream.until(ToolStarted, lambda s: s.call_id == command.call.call_id)
            await holds(api.workspace(session_id) / "log.txt", "line\n")
            # The only worker holds the session. A second one comes up and must leave it alone.
            await start(process_config(tmp_path, postgres_url, "worker"))
            assert await client.status(session_id) == "running"
            assert command_starts(await client.log(session_id)) == [1]

            await holder.kill()
            await asyncio.to_thread((api.workspace(session_id) / "go").touch)
            completed = await stream.until(RunCompleted)

        events = stream.events
        assert events == await client.replays(session_id)
        (result,) = [c for c in of(events, ToolCompleted) if c.call_id == command.call.call_id]
        assert result.error is not None
        assert result.error.kind == "interrupted"
        assert command_starts(events) == [1]
        assert completed.status == "completed"
        assert await eventually(lambda: client.status(session_id), lambda s: s == "idle")
    log = api.workspace(session_id) / "log.txt"
    assert await asyncio.to_thread(log.read_text) == "line\n"

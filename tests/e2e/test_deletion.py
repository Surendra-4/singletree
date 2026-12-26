"""A session that is deleted while the engine works on it, in the middle of one of its steps."""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree import deletion
from singletree.config import SandboxConfig
from singletree.protocols import Sandbox
from singletree.sandbox import snapshots

from .stack import Client, Server, config_for, eventually, serving, tool

IMAGE = "singletree-sandbox:latest"


def docker(*arguments: str) -> str:
    run = subprocess.run(["docker", *arguments], capture_output=True, text=True, check=False)
    return run.stdout.strip()


@pytest.fixture(params=["unsafe-process", pytest.param("docker", marks=pytest.mark.docker)])
async def server(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Server]:
    if request.param == "docker" and (
        shutil.which("docker") is None or not docker("image", "inspect", IMAGE)
    ):
        pytest.skip(f"docker or the image {IMAGE} is not available")
    sandbox = SandboxConfig(driver=request.param, root=tmp_path / "workspaces", image=IMAGE)
    async with serving(config_for(tmp_path, sandbox=sandbox)) as running:
        yield running
    if request.param == "docker":
        left = docker("ps", "--all", "--quiet", "--filter", f"label=singletree.root={sandbox.root}")
        if left:
            docker("rm", "--force", *left.split())


def left_of(server: Server, session_id: str) -> list[str]:
    """Every file, directory and container that is named after the session."""
    root = server.config.sandbox.root
    left = [str(path.relative_to(root)) for path in root.rglob(f"*{session_id}*")]
    if server.config.sandbox.driver == "docker":
        names = docker("ps", "--all", "--format", "{{.Names}}", "--filter", f"name={session_id}")
        left += names.splitlines()
    return left


async def the_drive_ended_quietly(server: Server, caplog: pytest.LogCaptureFixture) -> None:
    async def said() -> list[str]:
        return [r.getMessage() for r in caplog.records if r.name == "singletree.scheduler.worker"]

    await eventually(said, bool)
    assert await said() == ["session deleted while it was at work"]
    failures = server.runtime.metrics.registry.get_sample_value(
        "singletree_worker_failures_total", {"kind": "drive"}
    )
    assert failures == 0
    assert [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR] == []


async def test_a_deletion_while_a_command_runs_leaves_nothing_behind(
    server: Server, client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="singletree.scheduler.worker")
    session_id = await client.create_session()
    waits = "touch started; while [ -e started ]; do sleep 0.05; done"

    await client.say(session_id, tool("run", command=waits))
    started = server.config.sandbox.root / session_id / "started"
    await eventually(lambda: asyncio.to_thread(started.exists), bool)
    deleted = await client.http.delete(f"/v1/sessions/{session_id}")
    assert deleted.status_code == 204

    await the_drive_ended_quietly(server, caplog)
    assert await asyncio.to_thread(left_of, server, session_id) == []


async def test_a_deletion_just_before_the_engine_looks_for_a_file_leaves_nothing_behind(
    server: Server,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The model names a file that no tool result has shown, so the engine asks the sandbox for
    it: that would make the workspace, and the container, again."""
    caplog.set_level(logging.INFO, logger="singletree.scheduler.worker")
    store, sandboxes = server.runtime.store, server.runtime.sandboxes
    get = sandboxes.get

    async def overtaken(session_id: str, tenant_id: str) -> Sandbox:
        await deletion.delete_session(store, sandboxes, session_id)
        return await get(session_id, tenant_id)

    monkeypatch.setattr(sandboxes, "get", overtaken)
    session_id = await client.create_session(features={"env_brief": False})

    await client.say(session_id, tool("read_file", path="ghost.txt"))

    await the_drive_ended_quietly(server, caplog)
    assert await asyncio.to_thread(left_of, server, session_id) == []


async def test_a_deletion_while_a_snapshot_is_taken_is_no_failure(
    server: Server,
    client: Client,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="singletree.scheduler.worker")
    store, sandboxes = server.runtime.store, server.runtime.sandboxes
    session_id = await client.create_session()
    loop, replace = asyncio.get_running_loop(), snapshots.os.replace
    waiting = [lambda: deletion.delete_session(store, sandboxes, session_id)]

    def overtaken(source: str, target: Path) -> None:
        """What the snapshot has written so far is about to get its name."""
        if waiting:
            asyncio.run_coroutine_threadsafe(waiting.pop()(), loop).result(timeout=60)
        replace(source, target)

    monkeypatch.setattr(snapshots.os, "replace", overtaken)

    await client.say(session_id, tool("write_file", path="a.txt", content="x"))

    await the_drive_ended_quietly(server, caplog)
    assert await asyncio.to_thread(left_of, server, session_id) == []

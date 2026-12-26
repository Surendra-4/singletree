"""A provider as the engine and the server use it, on the process driver."""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path

import pytest
from sandbox_support import eventually

from singletree.config import SandboxConfig
from singletree.protocols import (
    FileChange,
    NotFound,
    SandboxBusy,
    SandboxError,
    SandboxUnavailable,
)
from singletree.sandbox import open_sandbox_provider, snapshots
from singletree.sandbox.docker import DockerSandboxProvider
from singletree.sandbox.process import ProcessSandboxProvider


def test_the_configured_driver_is_opened(root: Path) -> None:
    unsafe = open_sandbox_provider(SandboxConfig(driver="unsafe-process", root=root))
    default = open_sandbox_provider(SandboxConfig(root=root))

    assert isinstance(unsafe, ProcessSandboxProvider)
    assert isinstance(default, DockerSandboxProvider)


async def test_a_session_keeps_its_sandbox_and_sessions_do_not_share_files(
    provider: ProcessSandboxProvider,
) -> None:
    first = await provider.get("ses_1", "tenant_1")
    second = await provider.get("ses_2", "tenant_2")
    await first.write_file("mine.txt", b"1")

    assert await provider.get("ses_1", "tenant_1") is first
    assert await second.stat("mine.txt") is None
    with pytest.raises(SandboxError):
        await second.read_file("../ses_1/mine.txt")


@pytest.mark.parametrize("session_id", ["", ".", "..", "../x", "a/b", ".snapshots", "-x", "x" * 65])
async def test_a_session_id_that_is_not_a_plain_name_is_rejected(
    provider: ProcessSandboxProvider, session_id: str
) -> None:
    with pytest.raises(ValueError, match="session id"):
        await provider.get(session_id, "tenant_1")
    with pytest.raises(ValueError, match="session id"):
        await provider.snapshot(session_id)
    with pytest.raises(ValueError, match="session id"):
        await provider.destroy(session_id)
    with pytest.raises(ValueError, match="session id"):
        await provider.clone("ses_1", None, session_id, "tenant_1")


async def test_selftest_runs_a_command_and_warns_that_nothing_is_isolated(
    provider: ProcessSandboxProvider, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)

    await provider.selftest()

    assert "NOT isolated" in caplog.text


async def test_snapshot_diff_read_and_clone(provider: ProcessSandboxProvider, root: Path) -> None:
    sandbox = await provider.get("ses_1", "tenant_1")
    await sandbox.write_file("a.txt", b"v1")
    first = await provider.snapshot("ses_1")
    await sandbox.write_file("a.txt", b"v2")
    await sandbox.write_file("b.txt", b"new")
    second = await provider.snapshot("ses_1")
    assert first is not None
    assert second is not None

    await provider.clone("ses_1", first, "ses_2", "tenant_1")
    fork = await provider.get("ses_2", "tenant_1")

    assert await provider.diff("ses_1", None, first) == [FileChange(path="a.txt", change="added")]
    assert await provider.diff("ses_1", first, second) == [
        FileChange(path="a.txt", change="modified"),
        FileChange(path="b.txt", change="added"),
    ]
    assert await provider.read_snapshot_file("ses_1", first, "a.txt") == b"v1"
    assert await fork.read_file("a.txt") == b"v1"
    assert await fork.stat("b.txt") is None
    assert await provider.diff("ses_2", first, second) == [
        FileChange(path="a.txt", change="modified"),
        FileChange(path="b.txt", change="added"),
    ]
    assert await provider.snapshot("ses_2") == first
    assert not (root / "ses_1" / ".snapshots").exists()


async def test_a_clone_that_is_cancelled_has_ended_before_its_caller_goes_on(
    provider: ProcessSandboxProvider, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The thread that copies cannot be stopped. Were it left alone, the workspace would appear
    after whoever cancelled the clone had cleared up."""
    await (await provider.get("ses_1", "tenant_1")).write_file("a.txt", b"x")
    snapshot = await provider.snapshot("ses_1")
    copying, go_on = threading.Event(), threading.Event()
    copy = snapshots.shutil.copyfileobj

    def held(*args: object) -> None:
        copying.set()
        assert go_on.wait(20)
        copy(*args)

    monkeypatch.setattr(snapshots.shutil, "copyfileobj", held)
    clone = asyncio.create_task(provider.clone("ses_1", snapshot, "ses_2", "tenant_1"))
    assert await asyncio.to_thread(copying.wait, 20)

    clone.cancel()
    await asyncio.sleep(0.01)
    assert not clone.done()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await clone

    assert (root / "ses_2" / "a.txt").read_text() == "x"


async def test_clone_of_nothing_is_an_empty_workspace(provider: ProcessSandboxProvider) -> None:
    await provider.clone("ses_1", None, "ses_2", "tenant_1")

    assert await (await provider.get("ses_2", "tenant_1")).walk() == []


async def test_a_session_that_never_ran_anything_snapshots_as_empty(
    provider: ProcessSandboxProvider,
) -> None:
    snapshot = await provider.snapshot("ses_9")

    assert snapshot is not None
    assert await provider.diff("ses_9", None, snapshot) == []


async def test_a_workspace_over_the_configured_size_is_not_snapshotted(root: Path) -> None:
    provider = ProcessSandboxProvider(
        SandboxConfig(driver="unsafe-process", root=root, snapshot_max_mb=1)
    )
    sandbox = await provider.get("ses_1", "tenant_1")
    await sandbox.write_file("small.bin", b"x" * 1000)
    assert await provider.snapshot("ses_1") is not None

    await sandbox.write_file("big.bin", b"x" * (1024 * 1024))
    assert await provider.snapshot("ses_1") is None


async def test_destroy_removes_the_workspace_and_its_snapshots(
    provider: ProcessSandboxProvider, root: Path
) -> None:
    sandbox = await provider.get("ses_1", "tenant_1")
    await sandbox.write_file("a.txt", b"x")
    snapshot = await provider.snapshot("ses_1")
    assert snapshot is not None

    await provider.destroy("ses_1")
    await provider.destroy("ses_1")

    assert not (root / "ses_1").exists()
    assert not (root / ".snapshots" / "ses_1").exists()
    with pytest.raises(NotFound):
        await provider.diff("ses_1", None, snapshot)
    assert await (await provider.get("ses_1", "tenant_1")).walk() == []


async def test_no_more_sandboxes_run_at_once_than_the_limit(root: Path) -> None:
    """With this driver a sandbox runs for as long as one of its commands or file operations
    does, so none is ever idle and could be stopped for another."""
    provider = ProcessSandboxProvider(
        SandboxConfig(driver="unsafe-process", root=root, max_running=2)
    )
    first, second, third = [await provider.get(f"ses_{n}", "tenant_1") for n in (1, 2, 3)]
    wait = "touch started; while [ ! -e go ]; do sleep 0.01; done"
    working = [asyncio.create_task(box.exec(wait, timeout_s=30)) for box in (first, second)]
    started = [root / f"ses_{n}" / "started" for n in (1, 2)]
    await eventually(lambda: all(path.exists() for path in started))

    with pytest.raises(SandboxBusy):
        await third.walk()
    assert await provider.running() == 2
    assert await first.read_file("started") == b""  # a session that is running goes on

    await second.write_file("go", b"")
    await working[1]
    assert await third.walk() == []

    await first.write_file("go", b"")
    await working[0]
    assert [task.result().exit_code for task in working] == [0, 0]


def test_a_full_house_is_one_more_way_for_the_sandbox_to_be_unavailable() -> None:
    """What lets code that knows nothing of the limit, the engine's tool calls among it,
    treat it as it treats any other sandbox outage."""
    assert issubclass(SandboxBusy, SandboxUnavailable)

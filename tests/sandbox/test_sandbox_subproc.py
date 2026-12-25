"""Child processes are bounded in output and time, and never left behind."""

from __future__ import annotations

import asyncio
import sys

import pytest
from sandbox_support import eventually, process_alive

from singletree.sandbox import subproc


def python(code: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code)


async def test_run_returns_output_and_exit_code() -> None:
    code = (
        "import sys; print(sys.stdin.readline().upper()); "
        "print('oops', file=sys.stderr); sys.exit(3)"
    )
    done = await subproc.run(python(code), stdin=b"hello\n", timeout_s=30, stdout_limit=1000)

    assert done == subproc.Completed(3, b"HELLO\n\n", b"oops\n", False)


async def test_run_keeps_only_the_first_bytes_of_a_flood() -> None:
    done = await subproc.run(python("print('x' * 500_000)"), timeout_s=30, stdout_limit=10)

    assert done.stdout == b"x" * 10
    assert done.overflowed


async def test_missing_program_is_reported() -> None:
    with pytest.raises(FileNotFoundError):
        await subproc.run(("st-no-such-program",), timeout_s=5, stdout_limit=10)


async def test_deadline_kills_a_child_that_ignores_end_of_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(subproc, "_LINGER_S", 0.05)
    killed = []

    async def on_kill() -> None:
        killed.append(True)

    code = "import os, time; print(os.getpid(), flush=True); time.sleep(60)"
    with pytest.raises(TimeoutError):
        await subproc.run(python(code), timeout_s=0.5, stdout_limit=100, on_kill=on_kill)

    assert killed == [True]


async def test_a_child_that_stops_at_end_of_input_is_not_killed() -> None:
    killed = []

    async def on_kill() -> None:
        killed.append(True)

    with pytest.raises(TimeoutError):
        await subproc.run(("cat",), timeout_s=0.3, stdout_limit=100, on_kill=on_kill)

    assert killed == []


async def test_cancelling_the_caller_kills_the_child(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    monkeypatch.setattr(subproc, "_LINGER_S", 0.05)
    pid_file = tmp_path_factory.mktemp("subproc") / "pid"
    code = f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    task = asyncio.create_task(subproc.run(python(code), timeout_s=60, stdout_limit=100))
    await eventually(lambda: pid_file.exists() and pid_file.read_text() != "")

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not process_alive(int(pid_file.read_text()))

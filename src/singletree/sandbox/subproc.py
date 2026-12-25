"""Run a child process with bounded output and a deadline, and never leave it behind."""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from asyncio.subprocess import PIPE, Process
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass

_LINGER_S = 2.0  # after its stdin is closed, how long a child gets to exit before it is killed
_STDERR_LIMIT = 16_384
_cleanups: set[asyncio.Task[None]] = set()


@dataclass(frozen=True, slots=True)
class Completed:
    returncode: int
    stdout: bytes
    stderr: bytes
    overflowed: bool  # stdout was longer than the limit and was cut


async def run(
    argv: Sequence[str],
    *,
    stdin: bytes = b"",
    timeout_s: float,
    stdout_limit: int,
    env: Mapping[str, str] | None = None,
    on_kill: Callable[[], Awaitable[None]] | None = None,
) -> Completed:
    """Run `argv` to completion in its own process group.

    The child's stdin stays open until it exits, so a child that watches for end-of-input (the
    sandbox guest) can tell that its caller gave up. On the deadline and on cancellation stdin
    is closed, the child gets a moment to stop by itself, and then its group is killed and
    `on_kill` runs. That cleanup finishes even if the caller is cancelled again.

    Raises TimeoutError at the deadline and FileNotFoundError when the program does not exist.
    """
    process = await asyncio.create_subprocess_exec(
        *argv, stdin=PIPE, stdout=PIPE, stderr=PIPE, env=env, start_new_session=True
    )
    assert process.stdin is not None
    try:
        async with asyncio.timeout(timeout_s):
            return await _converse(process, stdin, stdout_limit)
    finally:
        process.stdin.close()
        if process.returncode is None:
            await _despite_cancellation(_give_up(process, on_kill))


async def _converse(process: Process, stdin: bytes, stdout_limit: int) -> Completed:
    assert process.stdin is not None
    assert process.stdout is not None
    assert process.stderr is not None
    (stdout, overflowed), (stderr, _), _, returncode = await asyncio.gather(
        _read(process.stdout, stdout_limit),
        _read(process.stderr, _STDERR_LIMIT),
        _write(process.stdin, stdin),
        process.wait(),
    )
    return Completed(returncode, stdout, stderr, overflowed)


async def _read(stream: asyncio.StreamReader, limit: int) -> tuple[bytes, bool]:
    """Read to the end, keeping the first `limit` bytes so a flood cannot exhaust memory."""
    kept = bytearray()
    overflowed = False
    while chunk := await stream.read(65536):
        room = limit - len(kept)
        kept += chunk[:room]
        overflowed = overflowed or len(chunk) > room
    return bytes(kept), overflowed


async def _write(pipe: asyncio.StreamWriter, data: bytes) -> None:
    # A child that exits without reading its input says why through its output and exit code.
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        pipe.write(data)
        await pipe.drain()


async def _give_up(process: Process, on_kill: Callable[[], Awaitable[None]] | None) -> None:
    try:
        async with asyncio.timeout(_LINGER_S):
            await process.wait()
        return
    except TimeoutError:
        pass
    with contextlib.suppress(ProcessLookupError):  # it exited in this very moment
        os.killpg(process.pid, signal.SIGKILL)
    await process.wait()
    if on_kill is not None:
        await on_kill()


async def _despite_cancellation(cleanup: Coroutine[None, None, None]) -> None:
    """Await `cleanup` in a task of its own, so cancelling the caller again cannot stop it."""
    task = asyncio.create_task(cleanup)
    _cleanups.add(task)
    task.add_done_callback(_cleanups.discard)
    await asyncio.shield(task)

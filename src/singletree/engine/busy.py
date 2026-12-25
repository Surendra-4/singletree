"""Waiting for a sandbox while every sandbox the deployment may run is in use.

`SandboxBusy` passes by itself when a command somewhere ends. So the operation that met it is
tried again after a pause, with longer pauses each time, for about a minute in all. Only then
does the fault reach the caller, who reports it as it reports any other sandbox outage.

A provider refuses before it starts anything. The refused operation has done nothing, and
repeating it alone is safe whatever it is and whatever the tool did before it: no command runs
twice because of a wait.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable

from singletree.protocols import DirEntry, ExecResult, Sandbox, SandboxBusy

logger = logging.getLogger(__name__)

# The pauses one tool call or one completion check may take, over all its operations.
BUSY_WAITS_S = (1.0, 2.0, 4.0, 8.0, 15.0, 30.0)


class WaitsOutBusy:
    """A session's sandbox for one tool call or one check, patient with a busy provider.

    `sleep` is cancelled with the caller, so a cancel of the run ends a wait at once.
    `on_wait` is told the length of each pause before it starts: whoever holds the call to a
    deadline moves the deadline by that much, because waiting is not the call running long.
    """

    def __init__(
        self,
        sandbox: Sandbox,
        sleep: Callable[[float], Awaitable[None]],
        *,
        on_wait: Callable[[float], None] | None = None,
    ) -> None:
        self._sandbox = sandbox
        self._sleep = sleep
        self._on_wait = on_wait
        self._waits = iter(BUSY_WAITS_S)

    async def exec(
        self, command: str, *, timeout_s: float, max_output_chars: int = 65_536
    ) -> ExecResult:
        return await self._patiently(
            lambda: self._sandbox.exec(
                command, timeout_s=timeout_s, max_output_chars=max_output_chars
            )
        )

    async def read_file(self, path: str, *, max_bytes: int = 1_000_000) -> bytes:
        return await self._patiently(lambda: self._sandbox.read_file(path, max_bytes=max_bytes))

    async def write_file(self, path: str, data: bytes) -> None:
        await self._patiently(lambda: self._sandbox.write_file(path, data))

    async def stat(self, path: str) -> DirEntry | None:
        return await self._patiently(lambda: self._sandbox.stat(path))

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        return await self._patiently(lambda: self._sandbox.walk(path, max_entries=max_entries))

    async def _patiently[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        while True:
            try:
                return await operation()
            except SandboxBusy:
                wait_s = next(self._waits, None)
                if wait_s is None:
                    raise
                logger.info("every sandbox is in use; trying again in %g s", wait_s)
                if self._on_wait is not None:
                    self._on_wait(wait_s)
                await self._sleep(wait_s)

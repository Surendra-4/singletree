"""The `unsafe-process` driver: commands run as the server's own user, with no isolation.

For development and tests only. The path rules keep the file tools inside the workspace, but a
command can read and change anything the server's user can.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from pathlib import Path

from singletree.config import SandboxConfig
from singletree.protocols import Sandbox, SandboxBusy, SandboxUnavailable
from singletree.sandbox.link import GUEST_ARGS, GuestSandbox
from singletree.sandbox.workspaces import COMMAND_ENV, WorkspaceProvider

logger = logging.getLogger(__name__)


class ProcessSandbox(GuestSandbox):
    def __init__(
        self,
        workspace: Path,
        running: Callable[[], AbstractAsyncContextManager[None]] = contextlib.nullcontext,
    ) -> None:
        # Nothing else ends a command's stray processes here, so the guest reaps them.
        super().__init__(reap=True)
        self._workspace = workspace
        self._running = running

    def _ready(self) -> AbstractAsyncContextManager[None]:
        return self._running()

    def _argv(self) -> Sequence[str]:
        return (sys.executable, *GUEST_ARGS, str(self._workspace))

    def _env(self) -> Mapping[str, str]:
        """A minimal environment: the server's own may hold secrets a command must not see."""
        return {
            "PATH": os.environ.get("PATH", os.defpath),
            "HOME": str(self._workspace),
            "LANG": "C.UTF-8",
            **COMMAND_ENV,
        }


class ProcessSandboxProvider(WorkspaceProvider):
    def __init__(self, config: SandboxConfig) -> None:
        super().__init__(config)
        self._max_running = config.max_running
        self._sandboxes: dict[str, ProcessSandbox] = {}
        self._running: Counter[str] = Counter()  # guests alive right now, by session

    async def selftest(self) -> None:
        logger.warning(
            "the unsafe-process sandbox driver is in use: commands are NOT isolated from this host"
        )
        await asyncio.to_thread(self._root.mkdir, mode=0o700, parents=True, exist_ok=True)
        result = await ProcessSandbox(self._root).exec("echo ready", timeout_s=30)
        if result.stdout.strip() != "ready":
            raise SandboxUnavailable(f"The process sandbox cannot run commands: {result.stderr}")

    async def get(self, session_id: str, tenant_id: str) -> Sandbox:
        sandbox = self._sandboxes.get(session_id)
        if sandbox is None:
            workspace = await self._open_workspace(session_id)
            sandbox = self._sandboxes.setdefault(
                session_id, ProcessSandbox(workspace, lambda: self._run_of(session_id))
            )
        return sandbox

    @contextlib.asynccontextmanager
    async def _run_of(self, session_id: str) -> AsyncIterator[None]:
        """Held while one guest of the session runs, within `max_running`.

        A sandbox of this driver is nothing but its guests, so the sandboxes running are
        the sessions with a guest alive. None of them is idle and could make way, so at the
        limit one more session is told to come back.
        """
        if session_id not in self._running and len(self._running) >= self._max_running:
            raise SandboxBusy
        self._running[session_id] += 1
        try:
            yield
        finally:
            self._running[session_id] -= 1
            if not self._running[session_id]:
                del self._running[session_id]

    async def destroy(self, session_id: str) -> None:
        self._sandboxes.pop(session_id, None)
        await self._delete_files(session_id)

    async def running(self) -> int:
        return len(self._running)

    async def close(self) -> None:
        self._sandboxes.clear()

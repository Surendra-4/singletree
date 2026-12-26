"""What every driver does with the workspace directories themselves: layout, snapshots, removal.

Layout under the configured root: `<session id>/` is a workspace, `.snapshots/<session id>/` its
snapshot store. A session id can never start with a dot, so the two cannot collide.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from pathlib import Path

from singletree.config import SandboxConfig
from singletree.protocols import FileChange
from singletree.sandbox.snapshots import SnapshotStore, remove_history, remove_tree

# What every command finds set besides HOME, in both drivers. Python and pytest leave caches
# next to the code they run. In a workspace every snapshot would record them, the interface
# would show them as changed files and a fork would carry them along, so they are switched
# off at the source.
COMMAND_ENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider"}

_SESSION_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def is_session_id(text: str) -> bool:
    """Whether `text` is safe as a directory name and as part of a container name."""
    return _SESSION_ID.fullmatch(text) is not None


async def to_the_end[T](work: Callable[[], T]) -> T:
    """Run `work`, which makes or removes files, on a thread. A thread cannot be stopped, so a
    caller that is cancelled waits for it all the same: whoever then clears up finds everything
    that was made, and nothing is made afterwards."""
    running = asyncio.ensure_future(asyncio.to_thread(work))
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        await asyncio.wait({running})
        if not running.cancelled():
            running.exception()  # seen: the cancellation is what the caller is told
        raise


class WorkspaceProvider:
    """The part of a `SandboxProvider` that is the same for every driver."""

    def __init__(self, config: SandboxConfig) -> None:
        self._root = config.root.resolve()
        self._snapshot_max_bytes = config.snapshot_max_mb * 1024 * 1024
        self._snapshot_locks: dict[str, asyncio.Lock] = {}

    def _workspace(self, session_id: str) -> Path:
        """The session's workspace directory. The id becomes a file name, so it is checked."""
        if not is_session_id(session_id):
            raise ValueError(f"not a usable session id: {session_id!r}")
        return self._root / session_id

    async def _open_workspace(self, session_id: str) -> Path:
        workspace = self._workspace(session_id)
        await to_the_end(lambda: workspace.mkdir(mode=0o700, parents=True, exist_ok=True))
        return workspace

    def _store(self, session_id: str) -> SnapshotStore:
        directory = self._root / ".snapshots" / self._workspace(session_id).name
        return SnapshotStore(directory, self._snapshot_max_bytes)

    async def snapshot(self, session_id: str) -> str | None:
        workspace = await self._open_workspace(session_id)
        async with self._snapshot_locks.setdefault(session_id, asyncio.Lock()):
            return await to_the_end(lambda: self._store(session_id).take(workspace))

    async def diff(self, session_id: str, older: str | None, newer: str) -> list[FileChange]:
        return await asyncio.to_thread(self._store(session_id).diff, older, newer)

    async def read_snapshot_file(
        self, session_id: str, snapshot_id: str, path: str, *, max_bytes: int | None = None
    ) -> bytes:
        return await asyncio.to_thread(self._store(session_id).read, snapshot_id, path, max_bytes)

    async def clone(
        self, source_session_id: str, snapshot_id: str | None, session_id: str, tenant_id: str
    ) -> None:
        source, heir = self._store(source_session_id), self._store(session_id)
        workspace = self._workspace(session_id)
        await to_the_end(lambda: source.restore(snapshot_id, workspace, heir))

    async def _delete_files(self, session_id: str) -> None:
        workspace = self._workspace(session_id)
        self._snapshot_locks.pop(session_id, None)
        await to_the_end(lambda: remove_tree(workspace))
        await to_the_end(lambda: remove_history(self._root / ".snapshots" / workspace.name))

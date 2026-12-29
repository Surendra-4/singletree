"""In-memory stand-ins for the parts the server talks to but does not own."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import PurePosixPath

from pydantic import JsonValue

from singletree.events import SessionConfig
from singletree.protocols import (
    DirEntry,
    DriveResult,
    ExecResult,
    FileChange,
    NotFound,
    SandboxError,
    Tool,
    ToolContext,
    ToolOutput,
    ToolSpec,
)
from singletree.testing import ImmediateScheduler


class FakeSandbox:
    """A workspace that is a dict of path to bytes."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files

    async def exec(
        self, command: str, *, timeout_s: float, max_output_chars: int = 65_536
    ) -> ExecResult:
        raise AssertionError("the server never runs commands")

    async def read_file(self, path: str, *, max_bytes: int = 1_000_000) -> bytes:
        try:
            return self.files[path][:max_bytes]
        except KeyError:
            raise SandboxError(f"no file {path}") from None

    async def write_file(self, path: str, data: bytes) -> None:
        self.files[path] = data

    async def stat(self, path: str) -> DirEntry | None:
        if path in self.files:
            return DirEntry(path=path, is_dir=False, size=len(self.files[path]))
        if any(PurePosixPath(path) in PurePosixPath(name).parents for name in self.files):
            return DirEntry(path=path, is_dir=True)
        return None

    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        return [
            DirEntry(path=name, is_dir=False, size=len(data))
            for name, data in sorted(self.files.items())
        ]


class FakeSandboxes:
    """A SandboxProvider whose workspaces and snapshots are dicts, with a record of what the
    server asked it to do."""

    def __init__(self) -> None:
        self.workspaces: dict[str, dict[str, bytes]] = {}
        self.snapshots: dict[tuple[str, str], dict[str, bytes]] = {}
        self.clones: list[tuple[str, str | None, str, str]] = []
        self.destroyed: list[str] = []
        self.fail_clone = False
        self.closed = False

    async def selftest(self) -> None:
        return None

    async def get(self, session_id: str, tenant_id: str) -> FakeSandbox:
        return FakeSandbox(self.workspaces.setdefault(session_id, {}))

    async def snapshot(self, session_id: str) -> str | None:
        snapshot_id = f"snap{len(self.snapshots) + 1}"
        self.snapshots[session_id, snapshot_id] = dict(self.workspaces.get(session_id, {}))
        return snapshot_id

    async def diff(self, session_id: str, older: str | None, newer: str) -> list[FileChange]:
        before = self.snapshots[session_id, older] if older is not None else {}
        after = self.snapshots[session_id, newer]
        changes = [
            FileChange(path=path, change="added" if path not in before else "modified")
            for path, data in after.items()
            if before.get(path) != data
        ]
        changes += [FileChange(path=path, change="deleted") for path in before if path not in after]
        return sorted(changes, key=lambda change: change.path)

    async def read_snapshot_file(
        self, session_id: str, snapshot_id: str, path: str, *, max_bytes: int | None = None
    ) -> bytes:
        try:
            return self.snapshots[session_id, snapshot_id][path][:max_bytes]
        except KeyError:
            raise NotFound(f"file {path} in snapshot {snapshot_id}") from None

    async def clone(
        self, source_session_id: str, snapshot_id: str | None, session_id: str, tenant_id: str
    ) -> None:
        if self.fail_clone:
            raise SandboxError("the disk is full")
        self.clones.append((source_session_id, snapshot_id, session_id, tenant_id))
        files = self.snapshots[source_session_id, snapshot_id] if snapshot_id is not None else {}
        self.workspaces[session_id] = dict(files)

    async def destroy(self, session_id: str) -> None:
        self.destroyed.append(session_id)
        self.workspaces.pop(session_id, None)

    async def running(self) -> int:
        return len(self.workspaces)

    async def close(self) -> None:
        self.closed = True


class NeverDriver:
    """A SessionDriver for a server that runs no worker."""

    async def drive(self, session_id: str, *, worker_id: str) -> DriveResult:
        raise AssertionError("no worker runs in these tests")


class _NamedTool:
    def __init__(self, name: str, *, mutating: bool) -> None:
        self.spec = ToolSpec(
            name=name, description=name, parameters={"type": "object"}, mutating=mutating
        )

    async def run(self, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        raise AssertionError("the server never runs tools")


class FakeTools:
    """A ToolRegistry that knows three tools by name: `read_file` and `delegate`, and `run`,
    which like the real one can change the workspace."""

    def __init__(self) -> None:
        self._tools = {
            "read_file": _NamedTool("read_file", mutating=False),
            "run": _NamedTool("run", mutating=True),
            "delegate": _NamedTool("delegate", mutating=False),
        }

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def writes_workspace(self, name: str) -> bool:
        tool = self._tools.get(name)
        return tool is None or tool.spec.mutating

    def specs(self, config: SessionConfig) -> list[ToolSpec]:
        named = config.tools
        return [tool.spec for name, tool in self._tools.items() if not named or name in named]


class CountingScheduler(ImmediateScheduler):
    """An InferenceScheduler whose stats are fixed numbers, to check how they are exported."""

    def stats(self) -> dict[str, JsonValue]:
        return {"endpoints": {"default": {"slots": 4, "running": 1, "waiting": 0}}, "fair": True}

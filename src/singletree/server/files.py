"""Workspace routes: the files of a session, live or as a snapshot recorded them."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator, Iterable
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import Response

from singletree.deletion import delete_session
from singletree.events import WorkspaceSnapshotted
from singletree.protocols import DirEntry, EventStore, Sandbox, SessionRecord
from singletree.server.errors import ApiError, invalid, not_found
from singletree.server.history import read_before
from singletree.server.schemas import Diff, FileList
from singletree.server.state import API_PREFIX, AppState, Owned, State, require_session

router = APIRouter(prefix=API_PREFIX)

_MAX_FILE_BYTES = 1_000_000


@router.get("/sessions/{session_id}/files")
async def list_files(session: Owned, state: State, snapshot: str | None = None) -> FileList:
    sandboxes = state.runtime.sandboxes
    if snapshot is None:
        async with _workspace_of(session, state) as sandbox:
            return FileList(entries=tuple(await sandbox.walk()))
    await _require_snapshots(state.runtime.store, session, snapshot)
    recorded = await sandboxes.diff(session.id, None, snapshot)
    return FileList(entries=tuple(_tree(change.path for change in recorded)))


@router.get("/sessions/{session_id}/files/content")
async def read_file(
    session: Owned,
    state: State,
    path: Annotated[str, Query(min_length=1)],
    snapshot: str | None = None,
) -> Response:
    """The file's bytes. They are served as opaque data so that a browser never renders a
    workspace file as a page of this origin."""
    sandboxes = state.runtime.sandboxes
    relative = _workspace_path(path)
    if snapshot is None:
        async with _workspace_of(session, state) as sandbox:
            entry = await sandbox.stat(relative)
            if entry is None or entry.is_dir:
                raise not_found(f"file {relative}")
            if entry.size > _MAX_FILE_BYTES:
                raise _too_large(relative, f"{entry.size} bytes")
            data = await sandbox.read_file(relative, max_bytes=_MAX_FILE_BYTES)
    else:
        await _require_snapshots(state.runtime.store, session, snapshot)
        # One byte more than the limit tells a longer file without reading all of it: a
        # snapshot can hold files up to the snapshot size limit.
        data = await sandboxes.read_snapshot_file(
            session.id, snapshot, relative, max_bytes=_MAX_FILE_BYTES + 1
        )
        if len(data) > _MAX_FILE_BYTES:
            raise _too_large(relative, f"more than {_MAX_FILE_BYTES} bytes")
    return Response(data, media_type="application/octet-stream")


@router.get("/sessions/{session_id}/diff")
async def diff(
    session: Owned,
    state: State,
    to: str,
    from_: Annotated[str | None, Query(alias="from")] = None,
) -> Diff:
    """What changed between two snapshots, or everything in `to` when `from` is left out."""
    wanted = [to] if from_ is None else [from_, to]
    await _require_snapshots(state.runtime.store, session, *wanted)
    return Diff(changes=tuple(await state.runtime.sandboxes.diff(session.id, from_, to)))


@contextlib.asynccontextmanager
async def _workspace_of(session: SessionRecord, state: AppState) -> AsyncIterator[Sandbox]:
    """The session's live workspace. To use it makes it, and a container, when there is none. So
    when the session was deleted meanwhile, both are removed again and the answer is 404."""
    runtime = state.runtime
    try:
        yield await runtime.sandboxes.get(session.id, session.tenant_id)
    finally:
        if await runtime.store.get_session(session.id) is None:
            await delete_session(runtime.store, runtime.sandboxes, session.id)
            await require_session(runtime.store, session.id, session.tenant_id)


async def _require_snapshots(store: EventStore, session: SessionRecord, *wanted: str) -> None:
    """Only snapshot ids the session's own log records reach the sandbox provider. The log is
    read from its end and only until they are found: the snapshots asked for are mostly the
    newest ones."""
    missing = set(wanted)
    async for event in read_before(store, session.id, session.head_seq):
        if isinstance(event.data, WorkspaceSnapshotted) and event.data.snapshot_id is not None:
            missing.discard(event.data.snapshot_id)
            if not missing:
                return
    raise not_found(f"snapshot {next(wanted_id for wanted_id in wanted if wanted_id in missing)}")


def _too_large(relative: str, size: str) -> ApiError:
    return ApiError(413, "file_too_large", f"{relative} has {size}; the limit is {_MAX_FILE_BYTES}")


def _workspace_path(path: str) -> str:
    parsed = PurePosixPath(path)
    if parsed.is_absolute() or ".." in parsed.parts or "\x00" in path:
        raise invalid("path: must be relative and stay inside the workspace")
    return str(parsed)


def _tree(files: Iterable[str]) -> list[DirEntry]:
    """Entries for a snapshot's files and the directories that hold them, sorted by path, so a
    snapshot lists in the same shape as a live workspace. A snapshot does not give sizes."""
    paths = set(files)
    directories = {str(parent) for path in paths for parent in PurePosixPath(path).parents[:-1]}
    return sorted(
        [DirEntry(path=path, is_dir=path in directories) for path in paths | directories],
        key=lambda entry: entry.path,
    )

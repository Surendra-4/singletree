"""Workspace routes: the files of a session, live or as a snapshot recorded them."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import Response

from singletree.protocols import DirEntry, EventStore
from singletree.server.errors import ApiError, invalid, not_found
from singletree.server.history import snapshot_ids
from singletree.server.schemas import Diff, FileList
from singletree.server.state import API_PREFIX, Owned, State

router = APIRouter(prefix=API_PREFIX)

_MAX_FILE_BYTES = 1_000_000


@router.get("/sessions/{session_id}/files")
async def list_files(session: Owned, state: State, snapshot: str | None = None) -> FileList:
    sandboxes = state.runtime.sandboxes
    if snapshot is None:
        sandbox = await sandboxes.get(session.id, session.tenant_id)
        return FileList(entries=tuple(await sandbox.walk()))
    await _require_snapshots(state.runtime.store, session.id, snapshot)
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
        sandbox = await sandboxes.get(session.id, session.tenant_id)
        entry = await sandbox.stat(relative)
        if entry is None or entry.is_dir:
            raise not_found(f"file {relative}")
        if entry.size > _MAX_FILE_BYTES:
            raise _too_large(relative, f"{entry.size} bytes")
        data = await sandbox.read_file(relative, max_bytes=_MAX_FILE_BYTES)
    else:
        await _require_snapshots(state.runtime.store, session.id, snapshot)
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
    await _require_snapshots(state.runtime.store, session.id, *wanted)
    return Diff(changes=tuple(await state.runtime.sandboxes.diff(session.id, from_, to)))


async def _require_snapshots(store: EventStore, session_id: str, *wanted: str) -> None:
    """Only snapshot ids the session's own log records reach the sandbox provider."""
    recorded = snapshot_ids(await store.read(session_id))
    for snapshot_id in wanted:
        if snapshot_id not in recorded:
            raise not_found(f"snapshot {snapshot_id}")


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

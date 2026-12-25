"""How the API reads a session's log.

What a log means (the open run, queued messages, pending approvals) is `singletree.state.fold`;
only what the engine's state does not keep is worked out here.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable

from singletree.events import Event, WorkspaceSnapshotted
from singletree.protocols import EventStore

_PAGE = 500


async def read_after(
    store: EventStore, session_id: str, after_seq: int = 0
) -> AsyncIterator[Event]:
    """The session's events after `after_seq`, oldest first, read a page at a time."""
    cursor = after_seq
    while True:
        page = await store.read(session_id, after_seq=cursor, limit=_PAGE)
        for event in page:
            yield event
        if len(page) < _PAGE:
            return
        cursor = page[-1].seq


def last_snapshot(events: Iterable[Event]) -> WorkspaceSnapshotted | None:
    """The newest record of the workspace in these events. Its id is None when the workspace
    could not be recorded at that point."""
    found = None
    for event in events:
        if isinstance(event.data, WorkspaceSnapshotted):
            found = event.data
    return found


def snapshot_ids(events: Iterable[Event]) -> set[str]:
    """The ids of the workspace snapshots the log records."""
    return {
        event.data.snapshot_id
        for event in events
        if isinstance(event.data, WorkspaceSnapshotted) and event.data.snapshot_id is not None
    }

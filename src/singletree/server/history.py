"""How the API reads a session's log, and the facts it takes from it."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable

from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    Event,
    MessageDelivered,
    RunCompleted,
    RunStarted,
    UserMessage,
    WorkspaceSnapshotted,
)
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


def pending_approvals(events: Iterable[Event]) -> set[str]:
    """Ids of the tool calls that were put to the user and have not been answered."""
    pending: set[str] = set()
    for event in events:
        if isinstance(event.data, ApprovalRequested):
            pending.add(event.data.call_id)
        elif isinstance(event.data, ApprovalResolved):
            pending.discard(event.data.call_id)
    return pending


def has_open_run(events: Iterable[Event]) -> bool:
    open_run = False
    for event in events:
        if isinstance(event.data, RunStarted):
            open_run = True
        elif isinstance(event.data, RunCompleted):
            open_run = False
    return open_run


def has_undelivered_message(events: Iterable[Event]) -> bool:
    """A user message is still waiting for the model to see it."""
    undelivered: set[str] = set()
    for event in events:
        if isinstance(event.data, UserMessage):
            undelivered.add(event.data.message_id)
        elif isinstance(event.data, MessageDelivered):
            undelivered.discard(event.data.message_id)
    return bool(undelivered)


def snapshot_ids(events: Iterable[Event]) -> list[str]:
    """The workspace snapshots the log records, oldest first."""
    return [e.data.snapshot_id for e in events if isinstance(e.data, WorkspaceSnapshotted)]

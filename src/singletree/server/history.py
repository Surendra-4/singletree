"""How the API reads a session's log.

What a log means (the open run, queued messages, pending approvals) is `singletree.state.fold`;
only what the engine's state does not keep is worked out here.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass

from singletree.events import (
    Event,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    WorkspaceSnapshotted,
)
from singletree.protocols import EventStore, ToolRegistry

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


@dataclass(frozen=True, slots=True)
class ForkPoint:
    """Where a fork's copy of the log ends, and the record of the workspace as it was there."""

    seq: int
    # None: nothing had changed the workspace yet. A record's id is None when the workspace
    # could not be recorded at that point.
    recorded: WorkspaceSnapshotted | None


def fork_point(log: Sequence[Event], at_seq: int, tools: ToolRegistry) -> ForkPoint | None:
    """Where a fork at `at_seq` ends and which record of the workspace it starts from, or None
    when the log holds no record of the files as they were at that point.

    `log` is the session's log from its first event to the one after `at_seq`, if there is one.

    A call of a mutating tool changes the workspace from its `tool.started` on, and what it
    left is recorded by the `workspace.snapshotted` the engine appends after its
    `tool.completed`. So, reading the first `at_seq` events:

    - No such call started after the newest record in them: that record is exact.
    - One did, the last of them has completed, and the next event is the record of that call:
      the caller means "after this call", so the fork ends at that record and starts from it.
    - Otherwise the files at that point were never recorded: the call was still running, the
      session takes no snapshots, or the engine stopped between the result and the record.

    A call that was refused (invalid or denied) never started, and changes nothing.
    """
    names: dict[str, str] = {}  # call id -> tool name
    recorded: WorkspaceSnapshotted | None = None
    changing: str | None = None  # the last mutating call started since `recorded`
    completed = False
    for event in log[:at_seq]:
        match event.data:
            case ToolRequested(call=call):
                names[call.call_id] = call.name
            case ToolStarted(call_id=call_id) if _may_change_files(tools, names.get(call_id)):
                changing, completed = call_id, False
            case ToolCompleted(call_id=call_id) if call_id == changing:
                completed = True
            case WorkspaceSnapshotted():
                recorded, changing = event.data, None
    if changing is None:
        return ForkPoint(at_seq, recorded)
    following = log[at_seq].data if len(log) > at_seq else None
    if completed and isinstance(following, WorkspaceSnapshotted) and following.call_id == changing:
        return ForkPoint(at_seq + 1, following)
    return None


def _may_change_files(tools: ToolRegistry, name: str | None) -> bool:
    """Whether a started call of the tool with this name can have changed the workspace. A
    call whose request is not in the log (None), or whose tool this server does not have, is
    taken to have: an imported log can hold either, and nothing says what the call did."""
    tool = tools.get(name) if name is not None else None
    return tool is None or tool.spec.mutating


def snapshot_ids(events: Iterable[Event]) -> set[str]:
    """The ids of the workspace snapshots the log records."""
    return {
        event.data.snapshot_id
        for event in events
        if isinstance(event.data, WorkspaceSnapshotted) and event.data.snapshot_id is not None
    }

"""How the API reads a session's log.

What a log means (the open run, queued messages, pending approvals) is `singletree.state.fold`;
only what the engine's state does not keep is worked out here.

A log can be as long as the server allows, and reading an event means parsing it. So nothing
here reads a log in one piece: it is read a page at a time, which gives the event loop back
between pages, and from its end where the answer is found there.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass

from singletree.events import (
    Event,
    RunCompleted,
    RunStarted,
    ToolCompleted,
    ToolRequested,
    ToolsOffered,
    ToolStarted,
    WorkspaceSnapshotted,
)
from singletree.offloop import off_loop
from singletree.protocols import OUTSIDE_WORKSPACE, EventStore, ToolRegistry
from singletree.state import PendingCall, SessionState, advance, fold

_PAGE = 500


async def read_after(
    store: EventStore, session_id: str, after_seq: int = 0, *, upto_seq: int | None = None
) -> AsyncIterator[Event]:
    """The session's events after `after_seq`, oldest first, read a page at a time. They end
    at `upto_seq` when it is given, else where the log ends."""
    async for page in _pages_after(store, session_id, after_seq, upto_seq):
        for event in page:
            yield event


async def _pages_after(
    store: EventStore, session_id: str, after_seq: int, upto_seq: int | None
) -> AsyncIterator[list[Event]]:
    cursor = after_seq
    while upto_seq is None or cursor < upto_seq:
        wanted = _PAGE if upto_seq is None else min(_PAGE, upto_seq - cursor)
        page = await store.read(session_id, after_seq=cursor, limit=wanted)
        if page:
            yield page
        if len(page) < wanted:
            return
        cursor = page[-1].seq


async def read_before(store: EventStore, session_id: str, head_seq: int) -> AsyncIterator[Event]:
    """The session's events up to `head_seq`, newest first, read a page at a time."""
    upper = head_seq
    while upper > 0:
        lower = max(upper - _PAGE, 0)
        page = await store.read(session_id, after_seq=lower, limit=upper - lower)
        for event in reversed(page):
            yield event
        upper = lower


async def state_at(store: EventStore, session_id: str, head_seq: int) -> SessionState:
    """What the log means up to `head_seq`. Each page is folded in as it is read, so the log
    is never held whole and no step of the work is longer than a page."""
    state = SessionState()
    async for page in _pages_after(store, session_id, 0, head_seq):
        state = advance(state, page)
    return state


async def pending_calls(
    store: EventStore, session_id: str, head_seq: int
) -> tuple[PendingCall, ...] | None:
    """The calls pending in the run that is open at `head_seq`, those of its sub-agent after
    its own, or None when no run is open.

    The log is read from `head_seq` back to the run's `run.started` and no further: which
    calls a run has pending, and where each stands, follows from the run's own events. So the
    answer costs the length of the run, not of the log.
    """
    newest_first: list[Event] = []
    async for event in read_before(store, session_id, head_seq):
        if isinstance(event.data, RunCompleted):
            return None
        newest_first.append(event)
        if isinstance(event.data, RunStarted):
            run = (await off_loop(len(newest_first), lambda: fold(reversed(newest_first)))).run
            assert run is not None  # it starts with `run.started` and holds no `run.completed`
            return run.calls if run.sub is None else (*run.calls, *run.sub.run.calls)
    return None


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

    A call that was refused (invalid or denied) never started, and changes nothing. Neither
    does a call of a tool that was added to the built-in ones.
    """
    names: dict[str, str] = {}  # call id -> tool name
    added: set[str] = set()  # names of the tools the log says were offered beside the registry's
    recorded: WorkspaceSnapshotted | None = None
    changing: str | None = None  # the last mutating call started since `recorded`
    completed = False
    for event in log[:at_seq]:
        match event.data:
            case ToolsOffered(tools=offered):
                added = {spec.name for spec in offered}
            case ToolRequested(call=call):
                names[call.call_id] = call.name
            case ToolStarted(call_id=call_id):
                name = names.get(call_id)
                if name not in added and _may_change_files(tools, name):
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
    taken to have: an imported log can hold either, and nothing says what the call did. The
    memory tools change notes and never files, also on a server that does not have them."""
    if name in OUTSIDE_WORKSPACE:
        return False
    return name is None or tools.writes_workspace(name)

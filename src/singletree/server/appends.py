"""How the API writes to a session log. Whoever appends publishes `Appended` afterwards."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from singletree.events import Appended, EventData
from singletree.protocols import SeqConflict, SessionRecord
from singletree.runtime import Runtime
from singletree.server.errors import ApiError
from singletree.server.state import require_session

_ATTEMPTS = 8


async def announce(runtime: Runtime, session_id: str, seq: int) -> None:
    """Tell stream readers that the log grew, and workers that there may be work."""
    await runtime.bus.publish(session_id, Appended(seq=seq))
    await runtime.bus.notify_work()


async def append_decided(
    runtime: Runtime, session: SessionRecord, decide: Callable[[int], Awaitable[EventData | None]]
) -> int:
    """Append the event `decide` derives from the log as it stands at a head, with `wake`, and
    announce it. `decide` is given the head and reads what it needs of the log up to there.

    The append is conditional on that head, so the decision cannot be made stale by a
    concurrent writer: on a conflict the session is looked up again and `decide` runs on its
    new head. Returns the seq of the appended event, or the head when `decide` returns None.
    """
    for attempt in range(_ATTEMPTS):
        if attempt > 0:
            session = await require_session(runtime.store, session.id, session.tenant_id)
        data = await decide(session.head_seq)
        if data is None:
            return session.head_seq
        try:
            stored = await runtime.store.append(
                session.id, [data], expected_seq=session.head_seq, wake=True
            )
        except SeqConflict:
            continue
        await announce(runtime, session.id, stored[-1].seq)
        return stored[-1].seq
    raise ApiError(409, "conflict", "the session kept changing; try again")

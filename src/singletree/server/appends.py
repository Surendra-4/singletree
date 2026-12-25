"""How the API writes to a session log. Whoever appends publishes `Appended` afterwards."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from singletree.events import Appended, Event, EventData
from singletree.protocols import SeqConflict
from singletree.runtime import Runtime
from singletree.server.errors import ApiError

_ATTEMPTS = 8


async def announce(runtime: Runtime, session_id: str, seq: int) -> None:
    """Tell stream readers that the log grew, and workers that there may be work."""
    await runtime.bus.publish(session_id, Appended(seq=seq))
    await runtime.bus.notify_work()


async def append_decided(
    runtime: Runtime, session_id: str, decide: Callable[[Sequence[Event]], EventData | None]
) -> int:
    """Append the event `decide` derives from the whole log, with `wake`, and announce it.

    The append is conditional on the head `decide` saw, so the decision cannot be made stale by
    a concurrent writer: on a conflict the new events are read and `decide` runs again. Returns
    the seq of the appended event, or the head when `decide` returns None.
    """
    events: list[Event] = []
    for _ in range(_ATTEMPTS):
        events += await runtime.store.read(session_id, after_seq=len(events))
        data = decide(events)
        if data is None:
            return len(events)
        try:
            stored = await runtime.store.append(
                session_id, [data], expected_seq=len(events), wake=True
            )
        except SeqConflict:
            continue
        await announce(runtime, session_id, stored[-1].seq)
        return stored[-1].seq
    raise ApiError(409, "conflict", "the session kept changing; try again")

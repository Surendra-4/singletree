"""Reading a log in pages, from either end, and no further than the answer needs."""

from __future__ import annotations

import contextlib

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    EventData,
    MessageDelivered,
    ModelCompleted,
    ProposedCall,
    RunCompleted,
    RunStarted,
    SessionConfig,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    UserMessage,
)
from singletree.server import history
from singletree.state import fold
from singletree.store.memory import MemoryStore

from .harness import CountingStore


def finished_run(n: int) -> list[EventData]:
    return [
        UserMessage(message_id=f"m{n}", text="hi"),
        RunStarted(run_id=f"r{n}"),
        MessageDelivered(message_id=f"m{n}"),
        RunCompleted(run_id=f"r{n}", status="completed"),
    ]


async def session_with(store: MemoryStore, events: list[EventData]) -> str:
    tenant = await store.create_tenant("acme")
    return (await store.create_session(tenant.id, SessionConfig(), events=events)).id


@pytest.fixture(autouse=True)
def pages_of_four(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "_PAGE", 4)


async def test_read_after_goes_page_by_page_and_stops_where_it_is_told() -> None:
    store = CountingStore()
    session_id = await session_with(store, [*finished_run(1), *finished_run(2), *finished_run(3)])

    everything = [event.seq async for event in history.read_after(store, session_id)]
    some = [event.seq async for event in history.read_after(store, session_id, 2, upto_seq=11)]
    store.events_read = 0
    none = [event.seq async for event in history.read_after(store, session_id, 5, upto_seq=5)]

    assert everything == list(range(1, 14))
    assert some == list(range(3, 12))
    assert (none, store.events_read) == ([], 0)


async def test_read_before_gives_the_newest_events_first() -> None:
    store = CountingStore()
    session_id = await session_with(store, [*finished_run(1), *finished_run(2), *finished_run(3)])

    backwards = [event.seq async for event in history.read_before(store, session_id, 10)]
    store.events_read = 0
    async with contextlib.aclosing(history.read_before(store, session_id, 13)) as events:
        newest = await anext(events)

    assert backwards == list(range(10, 0, -1))
    assert (newest.seq, store.events_read) == (13, 4)


async def test_the_pending_calls_of_an_open_run_are_read_from_its_start_only() -> None:
    store = CountingStore()
    listing = ToolCall(call_id="c1", name="run", args={"command": "ls"})
    open_run: list[EventData] = [
        UserMessage(message_id="m9", text="list the files"),
        RunStarted(run_id="r9"),
        MessageDelivered(message_id="m9"),
        ModelCompleted(call_id="g1", calls=(ProposedCall(call=listing),)),
        ToolRequested(call=listing, decision="ask"),
        ApprovalRequested(call_id="c1", summary="run: ls"),
    ]
    history_before = [event for n in range(10) for event in finished_run(n)]
    session_id = await session_with(store, [*history_before, *open_run])
    store.events_read = 0

    calls = await history.pending_calls(store, session_id, 47)

    assert calls is not None
    assert [(call.call.call_id, call.decision, call.approval_requested) for call in calls] == [
        ("c1", "ask", True)
    ]
    assert store.events_read == 8  # two pages: back to the `run.started` at seq 43


async def test_no_run_is_open_after_the_last_one_ended_or_before_any_began() -> None:
    store = CountingStore()
    ended = await session_with(store, [*finished_run(1), UserMessage(message_id="m2", text="x")])
    fresh = await session_with(store, [UserMessage(message_id="m1", text="x")])

    assert await history.pending_calls(store, ended, 6) is None
    assert await history.pending_calls(store, ended, 3) == ()
    assert await history.pending_calls(store, fresh, 2) is None


_CALL_IDS = st.sampled_from(["c1", "c2"])
_CALLS = st.builds(
    ToolCall, call_id=_CALL_IDS, name=st.sampled_from(["run", "read_file"]), args=st.just({})
)
_RUN_EVENTS = st.one_of(
    st.builds(UserMessage, message_id=st.sampled_from(["m1", "m2"]), text=st.just("hi")),
    st.builds(MessageDelivered, message_id=st.sampled_from(["m1", "m2"])),
    st.builds(RunStarted, run_id=st.just("r")),
    st.builds(RunCompleted, run_id=st.just("r"), status=st.just("completed")),
    st.builds(
        ModelCompleted,
        call_id=st.just("g"),
        calls=st.lists(st.builds(ProposedCall, call=_CALLS), max_size=2).map(tuple),
    ),
    st.builds(
        ToolRequested,
        call=_CALLS,
        origin=st.sampled_from(["model", "harness"]),
        decision=st.sampled_from(["allow", "ask"]),
    ),
    st.builds(ApprovalRequested, call_id=_CALL_IDS, summary=st.just("a call")),
    st.builds(
        ApprovalResolved,
        call_id=_CALL_IDS,
        decision=st.sampled_from(["allow", "deny"]),
        scope=st.sampled_from(["once", "session"]),
    ),
    st.builds(ToolStarted, call_id=_CALL_IDS, attempt=st.integers(1, 3)),
    st.builds(ToolCompleted, call_id=_CALL_IDS, ok=st.booleans()),
)


@given(st.lists(_RUN_EVENTS, max_size=30))
@settings(
    max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
async def test_the_pending_calls_read_from_the_end_are_those_of_the_whole_fold(
    events: list[EventData],
) -> None:
    """Whatever the log holds: reading back to the last `run.started` loses nothing that
    decides which calls are pending and where each stands."""
    store = MemoryStore()
    session_id = await session_with(store, events)
    run = fold(await store.read(session_id)).run

    calls = await history.pending_calls(store, session_id, len(events) + 1)

    assert calls == (None if run is None else run.calls)


@given(st.lists(_RUN_EVENTS, max_size=30), st.integers(1, 31))
@settings(
    max_examples=100, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
async def test_the_state_read_page_by_page_is_the_fold_up_to_that_head(
    events: list[EventData], head: int
) -> None:
    store = MemoryStore()
    session_id = await session_with(store, events)
    head = min(head, len(events) + 1)

    state = await history.state_at(store, session_id, head)

    assert state == fold((await store.read(session_id))[:head])

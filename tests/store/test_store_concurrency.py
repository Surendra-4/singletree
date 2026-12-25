"""The store's guarantees under concurrent callers, for every implementation."""

from __future__ import annotations

import asyncio

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from singletree.events import Event
from singletree.protocols import SeqConflict

from .conftest import Backend, message, new_session, queued_session

LEASE_S = 30.0


async def test_concurrent_appends_at_one_expected_seq_have_one_winner(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    results = await asyncio.gather(
        *(store.append(session.id, [message(n)], expected_seq=1) for n in range(16)),
        return_exceptions=True,
    )

    winners = [result for result in results if isinstance(result, list)]
    conflicts = [result for result in results if isinstance(result, SeqConflict)]
    assert (len(winners), len(conflicts)) == (1, 15)
    assert {conflict.head_seq for conflict in conflicts} == {2}
    assert await store.read(session.id, after_seq=1) == winners[0]


async def test_concurrent_retries_of_one_append_store_it_once(backend: Backend) -> None:
    store = backend.store
    session = await new_session(store)

    results = await asyncio.gather(
        *(store.append(session.id, [message("same")], dedupe_key="k") for _ in range(12))
    )

    assert all(result == results[0] for result in results)
    assert await store.read(session.id, after_seq=1) == results[0]


async def test_concurrent_claims_give_each_session_to_one_worker(backend: Backend) -> None:
    store = backend.store
    queued = {(await queued_session(store)).id for _ in range(24)}

    claims = await asyncio.gather(
        *(store.claim(f"w{n}", lease_s=LEASE_S, limit=5) for n in range(8))
    )

    claimed = [session_id for claim in claims for session_id in claim]
    assert len(claimed) == len(set(claimed))
    assert all(len(claim) <= 5 for claim in claims)
    while more := await store.claim("late", lease_s=LEASE_S, limit=24):
        claimed += more
    assert sorted(claimed) == sorted(queued)


@settings(
    max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    plan=st.lists(
        st.lists(st.tuples(st.integers(0, 3), st.integers(0, 3)), max_size=4),
        min_size=1,
        max_size=5,
    )
)
async def test_any_interleaving_of_appends_keeps_the_log_gapless(
    backend: Backend, plan: list[list[tuple[int, int]]]
) -> None:
    """`plan` gives each task its appends: how many events, after how many yields to the others.

    The store is shared by all examples, which is what a store is for; each gets a new session.
    """
    store = backend.store
    session = await new_session(store)

    async def run(task: int, appends: list[tuple[int, int]]) -> list[Event]:
        stored: list[Event] = []
        for step, (size, yields) in enumerate(appends):
            for _ in range(yields):
                await asyncio.sleep(0)
            batch = await store.append(
                session.id, [message(f"{task}.{step}.{n}") for n in range(size)]
            )
            assert [event.data for event in batch] == [
                message(f"{task}.{step}.{n}") for n in range(size)
            ]
            first = batch[0].seq if batch else 0
            assert [event.seq for event in batch] == list(range(first, first + size))
            stored += batch
        return stored

    per_task = await asyncio.gather(*(run(task, appends) for task, appends in enumerate(plan)))

    log = await store.read(session.id)
    appended = sum(size for appends in plan for size, _ in appends)
    assert [event.seq for event in log] == list(range(1, appended + 2))
    for stored in per_task:
        assert [event.seq for event in stored] == sorted(event.seq for event in stored)
    returned = sorted((event for stored in per_task for event in stored), key=lambda e: e.seq)
    assert returned == log[1:]

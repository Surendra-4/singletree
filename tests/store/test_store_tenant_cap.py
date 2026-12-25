"""The cap on the sessions one tenant has leased at once, which `claim` keeps in every store.

Every way a session is woken ends in `claim`, so this is the one place that holds a tenant to
its share of the workers: whatever queued the sessions, no more than the cap are driven.
"""

from __future__ import annotations

import asyncio
from collections import Counter

import pytest

from singletree.protocols import EventStore
from singletree.store.postgres import PostgresStore

from .conftest import CAP, Backend, Database, message, queued_session

LEASE_S = 600.0
SHORT_LEASE_S = 0.2
PAST_SHORT_LEASE_S = 0.3


async def tenant_with_queued(
    store: EventStore, count: int, name: str = "acme"
) -> tuple[str, list[str]]:
    """A tenant and this many of its sessions, queued one after the other."""
    tenant = await store.create_tenant(name)
    return tenant.id, [(await queued_session(store, tenant_id=tenant.id)).id for _ in range(count)]


async def status(store: EventStore, session_id: str) -> str:
    session = await store.get_session(session_id)
    assert session is not None
    return session.status


async def leased_per_tenant(store: EventStore, tenant_ids: list[str]) -> Counter[str]:
    running: Counter[str] = Counter()
    for tenant_id in tenant_ids:
        for session in await store.list_sessions(tenant_id, limit=200):
            running[tenant_id] += session.status == "running"
    return running


async def test_claim_leases_a_tenants_sessions_up_to_the_cap_and_no_further(
    capped: Backend,
) -> None:
    store = capped.store
    _, queued = await tenant_with_queued(store, 4)

    assert await store.claim("w1", lease_s=LEASE_S, limit=10) == queued[:CAP]
    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == []
    assert [await status(store, session_id) for session_id in queued] == [
        "running",
        "running",
        "queued",
        "queued",
    ]


async def test_a_session_held_back_is_claimed_when_one_of_its_tenants_is_released(
    capped: Backend,
) -> None:
    store = capped.store
    _, queued = await tenant_with_queued(store, 4)
    await store.claim("w1", lease_s=LEASE_S, limit=10)

    await store.release(queued[0], "w1", seen_seq=2)

    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == [queued[2]]
    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == []


async def test_sessions_of_other_tenants_are_claimed_past_a_tenant_at_its_cap(
    capped: Backend,
) -> None:
    """The longest-waiting session is not always the next one leased: a tenant at its cap
    must not hold up everybody queued behind it."""
    store = capped.store
    _, crowd = await tenant_with_queued(store, 5, "crowd")
    _, other = await tenant_with_queued(store, 1, "other")

    assert await store.claim("w1", lease_s=LEASE_S, limit=3) == [crowd[0], crowd[1], other[0]]
    assert await store.claim("w1", lease_s=LEASE_S, limit=3) == []
    await store.release(crowd[1], "w1", seen_seq=2)
    assert await store.claim("w1", lease_s=LEASE_S, limit=3) == [crowd[2]]
    assert await status(store, crowd[4]) == "queued"


async def test_the_limit_of_one_claim_and_the_cap_both_hold(capped: Backend) -> None:
    store = capped.store
    _, queued = await tenant_with_queued(store, 3)

    assert await store.claim("w1", lease_s=LEASE_S) == [queued[0]]
    assert await store.claim("w2", lease_s=LEASE_S) == [queued[1]]
    assert await store.claim("w3", lease_s=LEASE_S) == []
    assert await store.claim("w3", lease_s=LEASE_S, limit=0) == []


async def test_a_lease_that_ran_out_no_longer_counts_against_its_tenant(capped: Backend) -> None:
    store = capped.store
    _, queued = await tenant_with_queued(store, 3)
    assert await store.claim("w1", lease_s=SHORT_LEASE_S, limit=10) == queued[:CAP]

    await capped.elapse(PAST_SHORT_LEASE_S)

    # The crashed worker's sessions are still the longest waiting, and are taken over.
    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == queued[:CAP]
    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == []


async def test_a_session_that_is_woken_again_under_its_lease_still_counts_once(
    capped: Backend,
) -> None:
    store = capped.store
    _, queued = await tenant_with_queued(store, 3)
    await store.claim("w1", lease_s=LEASE_S, limit=10)

    await store.append(queued[0], [message("more")], wake=True)

    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == []
    await store.release(queued[0], "w1", seen_seq=2)  # input arrived late: it stays queued
    assert await store.claim("w2", lease_s=LEASE_S, limit=10) == [queued[2]]
    assert await status(store, queued[0]) == "queued"


async def test_a_store_without_a_cap_leases_every_queued_session(backend: Backend) -> None:
    store = backend.store
    _, queued = await tenant_with_queued(store, 5)

    assert await store.claim("w1", lease_s=LEASE_S, limit=10) == queued


async def test_concurrent_claims_never_put_a_tenant_over_its_cap(capped: Backend) -> None:
    store = capped.store
    tenants = [(await store.create_tenant(f"tenant {n}")).id for n in range(3)]
    for tenant_id in tenants * 6:
        await queued_session(store, tenant_id=tenant_id)

    claims = await asyncio.gather(
        *(store.claim(f"w{n}", lease_s=LEASE_S, limit=5) for n in range(8))
    )

    claimed = [session_id for claim in claims for session_id in claim]
    assert len(claimed) == len(set(claimed)) == CAP * len(tenants)
    assert await leased_per_tenant(store, tenants) == dict.fromkeys(tenants, CAP)


@pytest.mark.postgres
async def test_workers_in_several_processes_never_put_a_tenant_over_its_cap(
    postgres: Database,
) -> None:
    """Each worker process has connections of its own, so their claims really do run at the
    same time. Every round, each of them claims while sessions are also being released and
    woken: the cap must hold at every count, and be reached, since there is always more
    queued than the cap allows."""
    processes = [await postgres.open(CAP) for _ in range(4)]
    try:
        await processes[0].migrate()
        store = processes[0]
        tenants = [(await store.create_tenant(f"tenant {n}")).id for n in range(3)]
        for tenant_id in tenants * 8:
            await queued_session(store, tenant_id=tenant_id)

        held: list[tuple[int, str]] = []  # (which process, session)
        for round_ in range(25):
            giving_back, held = held[: len(held) // 2], held[len(held) // 2 :]
            claims = await asyncio.gather(
                *(
                    process.claim(f"w{n}", lease_s=LEASE_S, limit=3)
                    for n, process in enumerate(processes)
                    for _ in range(3)
                ),
                # Released with seen_seq 0: the session stays queued for another worker.
                *(
                    processes[n].release(session_id, f"w{n}", seen_seq=0)
                    for n, session_id in giving_back
                ),
            )
            for task, claim in enumerate(claims[: len(processes) * 3]):
                held += [(task // 3, session_id) for session_id in claim]

            running = await leased_per_tenant(store, tenants)
            assert max(running.values()) <= CAP, f"round {round_}: {running}"
            assert Counter(session_id for _, session_id in held).most_common(1)[0][1] == 1
        await store.claim("late", lease_s=LEASE_S, limit=10)
        assert await leased_per_tenant(store, tenants) == dict.fromkeys(tenants, CAP)
    finally:
        await asyncio.gather(*(process.close() for process in processes))


@pytest.mark.postgres
async def test_a_claim_waits_for_one_that_has_not_committed_and_then_counts_its_leases(
    postgres: Database,
) -> None:
    """What makes the cap exact: a claim never counts a tenant's leases while another claim
    is still taking some. Appends do not wait for either."""
    one, other = await postgres.open(1), await postgres.open(1)
    try:
        await one.migrate()
        assert isinstance(one, PostgresStore)
        _, queued = await tenant_with_queued(one, 3)
        async with one._pool.acquire() as connection:
            uncommitted = connection.transaction()
            await uncommitted.start()
            first = await connection.fetch("SELECT session_id FROM claim_sessions('w1', 600, 1, 1)")
            second = asyncio.create_task(other.claim("w2", lease_s=LEASE_S, limit=5))
            await asyncio.sleep(0.05)
            waited = not second.done()
            await asyncio.wait_for(other.append(queued[2], [message("more")], wake=True), 5)
            await uncommitted.commit()

        assert [row["session_id"] for row in first] == [queued[0]]
        assert waited
        assert await second == []
        assert [await status(other, session_id) for session_id in queued] == [
            "running",
            "queued",
            "queued",
        ]
    finally:
        await asyncio.gather(one.close(), other.close())

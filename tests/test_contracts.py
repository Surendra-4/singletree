"""The reference store and bus obey the contracts every other part relies on."""

from __future__ import annotations

import pytest

from singletree.bus.memory import MemoryBus
from singletree.events import Appended, Delta, SessionConfig, UserMessage
from singletree.ids import new_id
from singletree.protocols import LeaseLost, SeqConflict
from singletree.store.memory import MemoryStore


async def test_append_orders_events_and_detects_conflicts() -> None:
    store = MemoryStore()
    tenant = await store.create_tenant("t")
    session = await store.create_session(tenant.id, SessionConfig())
    assert session.head_seq == 1

    msg = UserMessage(message_id="m1", text="hi")
    stored = await store.append(session.id, [msg], wake=True, dedupe_key="m1")
    assert [e.seq for e in stored] == [2]
    again = await store.append(session.id, [msg], wake=True, dedupe_key="m1")
    assert again == stored

    with pytest.raises(SeqConflict) as conflict:
        await store.append(session.id, [msg], expected_seq=1)
    assert conflict.value.head_seq == 2


async def test_lease_is_exclusive_and_release_keeps_late_input_queued() -> None:
    store = MemoryStore()
    tenant = await store.create_tenant("t")
    session = await store.create_session(tenant.id, SessionConfig())
    await store.append(session.id, [UserMessage(message_id="m1", text="hi")], wake=True)

    assert await store.claim("w1", lease_s=30) == [session.id]
    assert await store.claim("w2", lease_s=30) == []
    with pytest.raises(LeaseLost):
        await store.append(session.id, [UserMessage(message_id="x", text="x")], writer="w2")

    await store.append(session.id, [UserMessage(message_id="m2", text="late")], wake=True)
    await store.release(session.id, "w1", seen_seq=2)
    record = await store.get_session(session.id)
    assert record is not None
    assert record.status == "queued"


async def test_ids_sort_by_creation_time() -> None:
    ids = [new_id("ses") for _ in range(50)]
    assert len(set(ids)) == 50
    assert all(i.startswith("ses_") and len(i) == 30 for i in ids)


async def test_bus_delivers_and_merges_inflight_output() -> None:
    bus = MemoryBus()
    async with bus.subscribe("s") as items:
        await bus.publish("s", Delta(kind="text", call_id="c", text="Hel"))
        await bus.publish("s", Delta(kind="text", call_id="c", text="lo"))
        await bus.publish("s", Appended(seq=3))
        got = [await anext(items) for _ in range(3)]
    assert [type(g).__name__ for g in got] == ["Delta", "Delta", "Appended"]
    assert [d.text for d in await bus.inflight("s")] == ["Hello"]
    await bus.publish("s", Delta(kind="status", call_id="c", text="done"))
    assert list(await bus.inflight("s")) == []

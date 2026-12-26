"""What `Bus` promises, checked against every implementation."""

from __future__ import annotations

import asyncio

import pytest

from singletree.bus import open_bus
from singletree.bus.memory import MemoryBus
from singletree.events import Appended, BusItem, Delta
from singletree.ids import new_id
from singletree.protocols import Bus

from .conftest import WAIT_S, inflight_becomes, rest, take


def text(call_id: str, piece: str) -> Delta:
    return Delta(kind="text", call_id=call_id, text=piece)


def done(call_id: str) -> Delta:
    return Delta(kind="status", call_id=call_id, text="done")


async def test_readers_get_every_item_in_the_order_published(bus: Bus) -> None:
    session_id = new_id("ses")
    published: list[BusItem] = [
        Delta(kind="reasoning", call_id="c1", text="Hm"),
        text("c1", "Hel"),
        text("c1", "Hel"),
        Appended(seq=3),
        done("c1"),
    ]

    async with bus.subscribe(session_id) as first, bus.subscribe(session_id) as second:
        for item in published:
            await bus.publish(session_id, item)

        assert await take(first, len(published)) == published
        assert await take(second, len(published)) == published


async def test_items_reach_only_readers_of_their_session(bus: Bus) -> None:
    one, other = new_id("ses"), new_id("ses")

    async with bus.subscribe(one) as one_items, bus.subscribe(other) as other_items:
        await bus.publish(one, Appended(seq=1))
        await bus.publish(other, Appended(seq=2))
        await bus.publish(one, Appended(seq=3))

        assert await take(other_items, 1) == [Appended(seq=2)]
        assert await take(one_items, 2) == [Appended(seq=1), Appended(seq=3)]


async def test_publishing_needs_no_reader(bus: Bus) -> None:
    session_id = new_id("ses")

    await bus.publish(session_id, text("c1", "unheard"))
    await bus.publish(session_id, Appended(seq=1))

    async with bus.subscribe(session_id) as items, asyncio.timeout(WAIT_S):
        await bus.publish(session_id, Appended(seq=2))
        async for item in items:
            if item == Appended(seq=2):
                break


async def test_inflight_merges_the_output_of_a_call_per_kind(bus: Bus) -> None:
    session_id, other = new_id("ses"), new_id("ses")

    await bus.publish(session_id, Delta(kind="reasoning", call_id="c1", text="Hm"))
    await bus.publish(session_id, text("c1", "Hel"))
    await bus.publish(session_id, Delta(kind="reasoning", call_id="c1", text="m"))
    await bus.publish(session_id, text("c1", "lo"))
    await bus.publish(session_id, Delta(kind="status", call_id="c1", text="thinking"))
    await bus.publish(other, text("c2", "elsewhere"))

    await inflight_becomes(
        bus, session_id, [Delta(kind="reasoning", call_id="c1", text="Hmm"), text("c1", "Hello")]
    )
    await inflight_becomes(bus, other, [text("c2", "elsewhere")])


async def test_inflight_forgets_a_call_when_it_is_done(bus: Bus) -> None:
    session_id = new_id("ses")
    await bus.publish(session_id, text("c1", "Hello"))
    await bus.publish(session_id, text("c2", "World"))
    await inflight_becomes(bus, session_id, [text("c1", "Hello"), text("c2", "World")])

    await bus.publish(session_id, done("c1"))

    assert list(await bus.inflight(session_id)) == [text("c2", "World")]
    await bus.publish(session_id, done("c2"))
    assert list(await bus.inflight(session_id)) == []


def queued(call_id: str, ahead: int) -> Delta:
    return Delta(kind="status", call_id=call_id, text="queued", ahead=ahead)


def started(call_id: str) -> Delta:
    return Delta(kind="status", call_id=call_id, text="started")


async def test_readers_are_told_how_many_calls_a_queued_one_found_waiting(bus: Bus) -> None:
    session_id = new_id("ses")
    published: list[BusItem] = [queued("c1", 3), started("c1"), text("c1", "Hello"), done("c1")]

    async with bus.subscribe(session_id) as items:
        for item in published:
            await bus.publish(session_id, item)

        assert await take(items, len(published)) == published


async def test_inflight_says_that_a_call_waits_for_a_slot_until_it_gets_one(bus: Bus) -> None:
    session_id = new_id("ses")
    await bus.publish(session_id, text("c1", "Hello"))
    await bus.publish(session_id, queued("c2", 3))
    await inflight_becomes(bus, session_id, [text("c1", "Hello"), queued("c2", 3)])

    await bus.publish(session_id, started("c2"))

    assert list(await bus.inflight(session_id)) == [text("c1", "Hello")]
    await bus.publish(session_id, text("c2", "World"))
    await inflight_becomes(bus, session_id, [text("c1", "Hello"), text("c2", "World")])


async def test_inflight_says_that_a_call_is_held_back_until_it_is_made(bus: Bus) -> None:
    session_id = new_id("ses")
    retrying = Delta(kind="status", call_id="c1", text="retrying")
    await bus.publish(session_id, retrying)
    await inflight_becomes(bus, session_id, [retrying])

    await bus.publish(session_id, started("c1"))

    assert list(await bus.inflight(session_id)) == []


async def test_inflight_forgets_a_queued_call_that_ends_without_a_slot(bus: Bus) -> None:
    session_id = new_id("ses")
    await bus.publish(session_id, queued("c1", 0))
    await inflight_becomes(bus, session_id, [queued("c1", 0)])

    await bus.publish(session_id, done("c1"))

    assert list(await bus.inflight(session_id)) == []
    await asyncio.sleep(0.03)  # a flush that was under way brings nothing back
    assert list(await bus.inflight(session_id)) == []


async def test_notify_work_wakes_a_waiting_worker(bus: Bus) -> None:
    await bus.wait_work(0.01)  # a bus may ask for one look around when it starts
    waiting = asyncio.create_task(bus.wait_work(3600))
    await asyncio.sleep(0.01)
    assert not waiting.done()

    await bus.notify_work()

    await asyncio.wait_for(waiting, WAIT_S)


async def test_work_notified_before_the_wait_is_not_missed(bus: Bus) -> None:
    await bus.notify_work()

    await asyncio.wait_for(bus.wait_work(3600), WAIT_S)


async def test_wait_work_returns_after_its_timeout(bus: Bus) -> None:
    await bus.wait_work(0.01)
    clock = asyncio.get_running_loop()
    started = clock.time()

    await bus.wait_work(0.03)

    assert clock.time() - started >= 0.025


async def test_reader_that_falls_too_far_behind_is_dropped(bus: Bus) -> None:
    session_id = new_id("ses")
    published = [Appended(seq=seq) for seq in range(1, 1100)]

    # Publishing does not wait for delivery, so a reader that only starts late is not yet a
    # reader that is behind. Items arrive in the order published: once the one for the other
    # session is here, everything before it has reached the slow reader's queue.
    other_id = new_id("ses")
    async with bus.subscribe(session_id) as slow, bus.subscribe(other_id) as other:
        for item in published:
            await bus.publish(session_id, item)
        await bus.publish(other_id, Appended(seq=1))
        assert await take(other, 1) == [Appended(seq=1)]
        received = await rest(slow)

    assert 0 < len(received) < len(published)
    assert received == sorted(received, key=published.index)


async def test_close_ends_every_reader(bus: Bus) -> None:
    session_id = new_id("ses")

    async with bus.subscribe(session_id) as items:
        await bus.publish(session_id, Appended(seq=1))
        assert await take(items, 1) == [Appended(seq=1)]
        await bus.close()

        assert await rest(items) == []


@pytest.mark.parametrize("url", ["memory://", "sqlite:///data/singletree.db"])
async def test_open_bus_keeps_a_single_process_in_memory(url: str) -> None:
    assert isinstance(await open_bus(url), MemoryBus)


async def test_open_bus_does_not_repeat_a_password_it_cannot_use() -> None:
    with pytest.raises(ValueError, match="'mysql'") as refused:
        await open_bus("mysql://admin:hunter2@db.example/singletree")

    assert "hunter2" not in str(refused.value)

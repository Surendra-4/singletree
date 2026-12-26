"""What only the PostgreSQL bus does: cross processes, fit NOTIFY, survive a lost connection."""

from __future__ import annotations

import asyncio
import logging

import pytest

from singletree.bus import open_bus
from singletree.bus import postgres as postgres_bus
from singletree.bus.postgres import LISTEN_APPLICATION_NAME, PostgresBus
from singletree.events import Appended, Delta, SessionConfig, UserMessage
from singletree.ids import new_id

from .conftest import FLUSH_S, WAIT_S, Postgres, Relay, inflight_becomes, take

pytestmark = pytest.mark.postgres

NOTIFY_LIMIT_BYTES = 8000


def text(call_id: str, piece: str) -> Delta:
    return Delta(kind="text", call_id=call_id, text=piece)


async def test_items_cross_from_one_process_to_another(postgres: Postgres) -> None:
    publisher, reader = await postgres.open_bus(), await postgres.open_bus()
    session_id = new_id("ses")
    await reader.wait_work(0.01)

    async with reader.subscribe(session_id) as items:
        await publisher.publish(session_id, text("c1", "Hel"))
        await publisher.publish(session_id, text("c1", "lo"))
        await publisher.publish(session_id, Appended(seq=7))
        await publisher.notify_work()

        assert await take(items, 3) == [text("c1", "Hel"), text("c1", "lo"), Appended(seq=7)]
    await asyncio.wait_for(reader.wait_work(3600), WAIT_S)
    await inflight_becomes(reader, session_id, [text("c1", "Hello")])
    await publisher.publish(session_id, Delta(kind="status", call_id="c1", text="done"))
    assert list(await reader.inflight(session_id)) == []


@pytest.mark.parametrize(
    "long_text",
    [
        "a" * 50_000,
        "😀" * 5_000 + 'quote " backslash \\ nul \x00 newline \n' * 300 + "é" * 9_000,
    ],
    ids=["repeating", "escaped"],
)
async def test_long_text_is_cut_into_notifications_that_fit(
    postgres: Postgres, long_text: str
) -> None:
    bus = await postgres.open_bus()
    session_id = new_id("ses")
    payload_sizes: asyncio.Queue[int] = asyncio.Queue()
    await postgres.admin.add_listener(
        "singletree_delta",
        lambda _conn, _pid, _channel, payload: payload_sizes.put_nowait(len(payload)),
    )

    async with bus.subscribe(session_id) as items:
        await bus.publish(session_id, text("c1", long_text))
        await bus.publish(session_id, Appended(seq=2))
        pieces = []
        while (item := (await take(items, 1))[0]) != Appended(seq=2):
            pieces.append(item)

    assert len(pieces) > 1
    assert {(piece.kind, piece.call_id) for piece in pieces} == {("text", "c1")}
    assert "".join(piece.text for piece in pieces) == long_text
    async with asyncio.timeout(WAIT_S):
        sizes = [await payload_sizes.get() for _ in pieces]
    assert max(sizes) < NOTIFY_LIMIT_BYTES


async def test_inflight_output_is_buffered_between_flushes(postgres: Postgres) -> None:
    bus = await postgres.open_bus(flush_s=3600)
    session_id = new_id("ses")

    for piece in ("Hel", "lo", " there"):
        await bus.publish(session_id, text("c1", piece))
    await asyncio.sleep(0.03)

    assert await postgres.admin.fetchval("SELECT count(*) FROM bus_inflight") == 0


async def test_flush_does_not_bring_back_a_call_that_is_done(postgres: Postgres) -> None:
    bus = await postgres.open_bus()
    session_id = new_id("ses")

    for round_ in range(20):
        await bus.publish(session_id, text(f"c{round_}", "Hello"))
        await asyncio.sleep(0.005 * (round_ % 4))
        await bus.publish(session_id, Delta(kind="status", call_id=f"c{round_}", text="done"))
    await asyncio.sleep(0.05)

    assert list(await bus.inflight(session_id)) == []


async def test_a_flush_with_nothing_to_write_leaves_no_transaction_open(postgres: Postgres) -> None:
    """A call that ends before the next flush leaves that flush without rows. A session left
    in a transaction by it would hold a lock on the table for as long as the bus is idle."""
    bus = await postgres.open_bus()
    session_id = new_id("ses")

    await bus.publish(session_id, text("c1", "Hello"))
    await bus.publish(session_id, Delta(kind="status", call_id="c1", text="done"))
    await asyncio.sleep(5 * FLUSH_S)

    async with postgres.admin.transaction():
        await postgres.admin.execute("LOCK TABLE bus_inflight IN ACCESS EXCLUSIVE MODE NOWAIT")


async def test_output_of_a_call_that_never_ended_stops_being_served(postgres: Postgres) -> None:
    bus = await postgres.open_bus()
    session_id = new_id("ses")
    await postgres.admin.execute(
        "INSERT INTO bus_inflight (session_id, call_id, kind, text, updated_at)"
        " VALUES ($1, 'c0', 'text', 'from a crashed worker', now() - interval '1 hour')",
        session_id,
    )

    assert list(await bus.inflight(session_id)) == []


async def test_a_call_that_waits_for_a_slot_is_reported_for_as_long_as_it_waits(
    postgres: Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Output that has been silent for long belongs to a worker that died, and is dropped. A
    call can wait for a slot for longer than that, and it is no less alive for it."""
    monkeypatch.setattr(postgres_bus, "_INFLIGHT_TTL_S", 0.6)
    monkeypatch.setattr(postgres_bus, "_PURGE_EVERY_S", 0.05)
    publisher, reader = await postgres.open_bus(), await postgres.open_bus()
    session_id = new_id("ses")
    waiting = Delta(kind="status", call_id="c2", text="queued", ahead=2)

    await publisher.publish(session_id, text("c1", "silent from here on"))
    await publisher.publish(session_id, waiting)
    await inflight_becomes(reader, session_id, [text("c1", "silent from here on"), waiting])

    await inflight_becomes(reader, session_id, [waiting])  # the silent output has aged out
    for _ in range(40):  # and as long again, at the least
        await asyncio.sleep(0.02)
        assert list(await reader.inflight(session_id)) == [waiting]

    await publisher.publish(session_id, Delta(kind="status", call_id="c2", text="started"))
    assert list(await reader.inflight(session_id)) == []
    assert await postgres.admin.fetchval("SELECT count(*) FROM bus_inflight") == 0


async def test_readers_get_the_head_after_the_listener_reconnects(postgres: Postgres) -> None:
    bus = await postgres.open_bus()
    tenant = await postgres.store.create_tenant("acme")
    session = await postgres.store.create_session(tenant.id, SessionConfig())
    await postgres.store.append(session.id, [UserMessage(message_id="m1", text="hi")])
    await bus.wait_work(0.01)

    # The second reader follows a session that has no log; it must not get in the way.
    async with bus.subscribe(session.id) as items, bus.subscribe(new_id("ses")):
        killed = await postgres.admin.fetch(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
            " WHERE application_name = $1 AND datname = current_database()",
            LISTEN_APPLICATION_NAME,
        )
        assert killed

        assert await take(items, 1) == [Appended(seq=2)]
        await asyncio.wait_for(bus.wait_work(3600), WAIT_S)
        await bus.publish(session.id, Appended(seq=3))
        assert await take(items, 1) == [Appended(seq=3)]


async def test_notifications_the_bus_cannot_read_are_dropped(postgres: Postgres) -> None:
    bus = await postgres.open_bus()
    session_id = new_id("ses")

    async with bus.subscribe(session_id) as items:
        for channel, payload in [
            ("singletree_delta", "not json"),
            ("singletree_delta", "5"),
            ("singletree_delta", '["only", "two"]'),
            ("singletree_delta", f'["{session_id}", "text", "c1", "no number"]'),
            ("singletree_delta", f'["{session_id}", "text", "c1", "no count of calls ahead", 0]'),
            ("singletree_delta", f'["{session_id}", "shouting", "c1", "text", 0, null]'),
            ("singletree_delta", f'["{session_id}", "status", "c1", "queued", 0, "many"]'),
            ("singletree_appended", f"{session_id} many"),
            ("singletree_appended", "no-seq"),
        ]:
            await postgres.admin.execute("SELECT pg_notify($1, $2)", channel, payload)
        await bus.publish(session_id, Appended(seq=1))

        assert await take(items, 1) == [Appended(seq=1)]


async def test_open_bus_opens_postgresql(postgres: Postgres) -> None:
    bus = await open_bus(postgres.dsn)
    try:
        assert isinstance(bus, PostgresBus)
    finally:
        await bus.close()


class Heard(logging.Handler):
    """Sets `event` when the bus logs a message containing `phrase`."""

    def __init__(self, phrase: str) -> None:
        super().__init__()
        self._phrase = phrase
        self.event = asyncio.Event()

    def emit(self, record: logging.LogRecord) -> None:
        if self._phrase in record.getMessage():
            self.event.set()


async def test_bus_recovers_after_the_database_was_unreachable(postgres: Postgres) -> None:
    tenant = await postgres.store.create_tenant("acme")
    session = await postgres.store.create_session(tenant.id, SessionConfig())
    relay = Relay(postgres.dsn)
    await relay.start()
    bus = await PostgresBus.open(relay.dsn, flush_s=FLUSH_S)
    failed_to_reconnect = Heard("bus cannot listen")
    logging.getLogger("singletree.bus.postgres").addHandler(failed_to_reconnect)
    try:
        await bus.wait_work(0.01)
        async with bus.subscribe(session.id) as items:
            await relay.stop()
            await bus.publish(session.id, Appended(seq=1))
            await bus.publish(session.id, text("c1", "lost"))
            await bus.notify_work()
            await asyncio.wait_for(failed_to_reconnect.event.wait(), WAIT_S)

            await relay.start()

            assert await take(items, 1) == [Appended(seq=1)]
            await asyncio.wait_for(bus.wait_work(3600), WAIT_S)
            await bus.publish(session.id, Appended(seq=2))
            assert await take(items, 1) == [Appended(seq=2)]
    finally:
        logging.getLogger("singletree.bus.postgres").removeHandler(failed_to_reconnect)
        await bus.close()
        await relay.stop()


async def test_output_a_flush_could_not_store_is_stored_by_a_later_one_and_logged_once(
    postgres: Postgres, caplog: pytest.LogCaptureFixture
) -> None:
    relay = Relay(postgres.dsn)
    await relay.start()
    bus = await PostgresBus.open(relay.dsn, flush_s=FLUSH_S)
    session_id = new_id("ses")
    failed_to_store = Heard("bus could not store in-flight output")
    logging.getLogger("singletree.bus.postgres").addHandler(failed_to_store)
    try:
        await relay.stop()
        await bus.publish(session_id, text("c1", "kept"))
        await asyncio.wait_for(failed_to_store.event.wait(), WAIT_S)
        await asyncio.sleep(5 * FLUSH_S)  # time for more flushes to fail

        await relay.start()

        await inflight_becomes(bus, session_id, [text("c1", "kept")])
        failures = [r for r in caplog.records if "could not store in-flight output" in r.message]
        assert len(failures) == 1
    finally:
        logging.getLogger("singletree.bus.postgres").removeHandler(failed_to_store)
        await bus.close()
        await relay.stop()


def output(piece: str) -> Delta:
    """A delta the bus only passes on: a status is not kept for late readers."""
    return Delta(kind="status", call_id="c1", text=piece)


async def test_a_burst_is_one_round_trip_and_repeated_tokens_all_arrive(
    postgres: Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One statement per token made the database the pace of every model call. In one
    statement, PostgreSQL would deliver equal notifications once, and tokens do repeat."""
    publisher, reader = await postgres.open_bus(), await postgres.open_bus()
    session_id = new_id("ses")
    round_trips = 0
    acquire = publisher._acquire

    def counting_acquire() -> object:
        nonlocal round_trips
        round_trips += 1
        return acquire()

    monkeypatch.setattr(publisher, "_acquire", counting_acquire)

    async with reader.subscribe(session_id) as items:
        for _ in range(300):
            await publisher.publish(session_id, output("the "))
        await publisher.publish(session_id, Appended(seq=2))
        await publisher.notify_work()

        assert await take(items, 301) == [output("the ")] * 300 + [Appended(seq=2)]
    await asyncio.wait_for(reader.wait_work(3600), WAIT_S)
    assert round_trips == 1


async def test_publishers_wait_while_the_sender_is_a_full_outbox_behind(
    postgres: Postgres, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(postgres_bus, "_OUTBOX_MAX", 8)
    bus = await postgres.open_bus()
    session_id = new_id("ses")

    async with bus.subscribe(session_id) as items:
        for n in range(100):
            await bus.publish(session_id, output(str(n)))
            assert len(bus._outbox) <= 8

        assert [delta.text for delta in await take(items, 100)] == [str(n) for n in range(100)]

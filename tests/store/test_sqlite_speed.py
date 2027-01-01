"""What keeps the SQLite store fast under load: one call per write transaction on the
writer's own thread, and an index behind each of the queries that are made often or that could
otherwise read through a log."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.events import SessionConfig, UserMessage
from singletree.store.sqlite import (
    CLAIM,
    COUNT_ACTIVE,
    COUNT_ACTIVE_TENANTS,
    COUNT_LIVE,
    COUNT_SESSIONS,
    LIST_FAMILY,
    LIST_LIVE,
    READ_DAYS,
    READ_TENANT_DAYS,
    READ_TENANT_STATS,
    TENANT_BY_EMAIL,
    SqliteStore,
    page_of_tenant_stats,
)

from .conftest import add_tenants


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SqliteStore]:
    store = await SqliteStore.open(tmp_path / "singletree.db")
    await store.migrate()
    await add_tenants(store, "tenant_1", "tenant_2")
    yield store
    await store.close()


def message(n: int) -> UserMessage:
    return UserMessage(message_id=f"msg_{n}", text=f"message {n}")


async def test_a_transaction_is_one_call_on_the_writer_thread(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Statement by statement, an append would cross to the thread and back six times, and
    each crossing waits for the event loop: under load that capped the whole server."""
    calls = 0
    submit = store._write_thread.submit

    def counting_submit(*args: object) -> object:
        nonlocal calls
        calls += 1
        return submit(*args)  # type: ignore[arg-type]  # forwards whatever the loop submits

    monkeypatch.setattr(store._write_thread, "submit", counting_submit)

    session = await store.create_session("tenant_1", SessionConfig(), events=[message(0)])
    assert calls == 1
    await store.append(session.id, [message(1), message(2)], wake=True, dedupe_key="msg_1")
    assert calls == 2
    assert [event.seq for event in await store.read(session.id)] == [1, 2, 3, 4]


async def test_a_key_is_written_once_a_day_and_not_at_every_request(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = await store.create_tenant("acme")
    _, secret = await store.create_api_key(tenant.id)
    writes: list[str] = []
    write = store._write

    async def noting_write(sql: str, *parameters: object) -> list[sqlite3.Row]:
        writes.append(sql)
        return await write(sql, *parameters)

    monkeypatch.setattr(store, "_write", noting_write)

    for _ in range(5):
        assert await store.resolve_api_key(secret) is not None

    assert len(writes) == 1


async def test_a_cancelled_write_leaves_the_writer_usable_and_the_log_gapless(
    store: SqliteStore,
) -> None:
    session = await store.create_session("tenant_1", SessionConfig())
    for n in range(20):
        doomed = asyncio.create_task(store.append(session.id, [message(n)]))
        await asyncio.sleep(0)
        doomed.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await doomed

    (last,) = await store.append(session.id, [message(99)])

    seqs = [event.seq for event in await store.read(session.id)]
    assert seqs == list(range(1, len(seqs) + 1))
    assert last.seq == seqs[-1]


async def test_counting_active_sessions_reads_only_the_active_ones(
    store: SqliteStore, tmp_path: Path
) -> None:
    """A message is posted far more often than a tenant's session count shrinks: the count
    must not read every session the tenant ever had."""
    await store.create_session("tenant_1", SessionConfig())
    queued = await store.create_session("tenant_1", SessionConfig())
    await store.append(queued.id, [message(1)], wake=True)

    with contextlib.closing(sqlite3.connect(tmp_path / "singletree.db")) as db:
        plan = db.execute(f"EXPLAIN QUERY PLAN {COUNT_ACTIVE}", ("tenant_1", 0)).fetchall()

    assert "USING INDEX sessions_active" in plan[0][-1]
    assert await store.count_active("tenant_1") == 1


async def test_a_whole_log_is_written_out_on_the_writer_thread(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fork or an import stores a session with its whole log. Serialising 20,000 events
    on the event loop would stop every other request for as long as it takes."""
    threads: set[str] = set()
    dump = UserMessage.model_dump_json

    def noting_dump(message: UserMessage) -> str:
        threads.add(threading.current_thread().name)
        return dump(message)

    monkeypatch.setattr(UserMessage, "model_dump_json", noting_dump)

    session = await store.create_session(
        "tenant_1", SessionConfig(), events=[message(n) for n in range(50)]
    )
    await store.append(session.id, [message(50)])

    assert len(threads) == 1
    assert next(iter(threads)).startswith("sqlite-writer")
    assert [event.seq for event in await store.read(session.id)] == list(range(1, 53))


async def test_a_claim_reads_only_the_active_sessions(store: SqliteStore, tmp_path: Path) -> None:
    """Workers claim all the time. Counting each tenant's leases and ranking what is queued
    must not read every session there ever was."""
    for n in range(4):
        session = await store.create_session(f"tenant_{n % 2 + 1}", SessionConfig())
        await store.append(session.id, [message(n)], wake=n > 0)

    with contextlib.closing(sqlite3.connect(tmp_path / "singletree.db")) as db:
        asked = {"worker": "w", "until": 0, "now": 0, "cap": 1, "limit": 5}
        plan = [row[-1] for row in db.execute(f"EXPLAIN QUERY PLAN {CLAIM}", asked)]

    reads = [step for step in plan if step.startswith(("SCAN s", "SEARCH s"))]
    assert reads
    assert all("USING" in step and "INDEX" in step for step in reads), plan
    assert len(await store.claim("w1", lease_s=30, limit=5)) == 3


async def test_counting_a_tenants_sessions_reads_an_index_and_no_session(
    store: SqliteStore, tmp_path: Path
) -> None:
    """Every created session is counted against its tenant's limit first."""
    await store.create_session("tenant_1", SessionConfig())
    await store.create_session("tenant_1", SessionConfig())
    await store.create_session("tenant_2", SessionConfig())

    with contextlib.closing(sqlite3.connect(tmp_path / "singletree.db")) as db:
        plan = db.execute(f"EXPLAIN QUERY PLAN {COUNT_SESSIONS}", ("tenant_1",)).fetchall()

    assert "USING COVERING INDEX sessions_by_tenant" in plan[0][-1]
    assert await store.count_sessions("tenant_1") == 2


async def test_listing_a_family_goes_to_its_sessions_and_to_single_events_of_each(
    store: SqliteStore, tmp_path: Path
) -> None:
    """A session may hold 20,000 events and a tenant hundreds of sessions, and neither the
    logs nor the tenant's other sessions may be read through for one family."""
    root = await store.create_session("tenant_1", SessionConfig(), events=[message(1)])
    await store.create_session("tenant_1", SessionConfig(), parent_id=root.id, forked_at_seq=1)

    with contextlib.closing(sqlite3.connect(tmp_path / "singletree.db")) as db:
        asked = {"tenant": "tenant_1", "session": root.id, "limit": 5, "chars": 5}
        plan = [row[-1] for row in db.execute(f"EXPLAIN QUERY PLAN {LIST_FAMILY}", asked)]

    searches = [
        step.replace("USING COVERING INDEX", "USING INDEX").partition(" USING INDEX ")
        for step in plan
        if step.startswith("SEARCH ") and "AUTOMATIC" not in step  # the query's own result
    ]
    by_id = "sqlite_autoindex_sessions_1 (id=?)"
    assert {(table.removeprefix("SEARCH "), index) for table, _, index in searches} == {
        ("sessions", by_id),
        ("parent", "sessions_by_tenant (tenant_id=? AND id=?)"),
        ("s", by_id),
        ("fork", "sessions_by_parent (tenant_id=? AND parent_id=?)"),
        ("message", "sqlite_autoindex_events_1 (session_id=? AND seq=?)"),
        ("events", "events_messages (session_id=? AND seq>?)"),
        ("events", "events_deliveries (session_id=? AND <expr>=? AND seq>?)"),
        ("events", "events_run_ends (session_id=? AND seq>?)"),
    }, plan
    scanned = {step.split()[1] for step in plan if step.startswith("SCAN ")}
    assert not scanned & {"sessions", "parent", "s", "fork", "message", "events"}, plan
    assert len(await store.list_family("tenant_1", root.id, limit=5)) == 2


def plan_of(path: Path, query: str) -> list[str]:
    """The steps of a query of the admin page, with something bound to each of its names."""
    names = ("today", "week", "month", "since", "until", "tenant", "search", "place", "id", "email")
    asked = dict.fromkeys(names, "x")
    with contextlib.closing(sqlite3.connect(path)) as db:
        rows = db.execute(f"EXPLAIN QUERY PLAN {query}", asked | {"now": 0, "limit": 5})
        return [row[-1] for row in rows]


@pytest.mark.parametrize(
    ("query", "reads"),
    [
        (COUNT_ACTIVE_TENANTS, ["tenant_usage USING INDEX tenant_usage_by_day (day>"]),
        (READ_DAYS, ["tenant_usage USING INDEX tenant_usage_by_day (day>"]),
        (READ_TENANT_DAYS, ["tenant_usage USING PRIMARY KEY (tenant_id=? AND day>"]),
        (COUNT_LIVE, ["sessions USING INDEX sessions_active"]),
        (LIST_LIVE, ["s USING INDEX sessions_active"]),
        (
            page_of_tenant_stats("name", descending=False, after=True),
            [
                "t USING INDEX tenants_by_name",
                "sessions USING COVERING INDEX sessions_by_tenant (tenant_id=?)",
                "api_keys USING COVERING INDEX api_keys_by_tenant (tenant_id=?)",
            ],
        ),
        (
            page_of_tenant_stats("created", descending=True, after=True),
            ["t USING INDEX tenants_by_creation"],
        ),
        (
            page_of_tenant_stats("last_active", descending=True, after=False),
            ["tenant_usage USING PRIMARY KEY (tenant_id=?"],
        ),
        (
            READ_TENANT_STATS,
            [
                "tenant_usage USING PRIMARY KEY (tenant_id=? AND day>",
                "sessions USING COVERING INDEX sessions_by_tenant (tenant_id=?)",
            ],
        ),
        (TENANT_BY_EMAIL, ["tenants USING INDEX tenants_by_email (email_compared=?)"]),
    ],
    ids=[
        "active",
        "days",
        "tenant days",
        "live count",
        "live list",
        "users by name",
        "users by time",
        "users by activity",
        "one user",
        "user by email",
    ],
)
async def test_what_the_admin_page_asks_goes_by_an_index(
    store: SqliteStore, tmp_path: Path, query: str, reads: list[str]
) -> None:
    """The page asks for its overview every few seconds: it must not read every day of usage
    or every session there ever was."""
    plan = plan_of(tmp_path / "singletree.db", query)

    for read in reads:
        assert any(read in step for step in plan), plan

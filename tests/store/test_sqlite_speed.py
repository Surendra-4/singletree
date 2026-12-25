"""What keeps the SQLite store fast under load: one call per write transaction on the
writer's own thread, and an index behind the count every posted message makes."""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from singletree.events import SessionConfig, UserMessage
from singletree.store.sqlite import COUNT_ACTIVE, COUNT_SESSIONS, SqliteStore


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SqliteStore]:
    store = await SqliteStore.open(tmp_path / "singletree.db")
    await store.migrate()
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

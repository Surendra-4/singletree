"""Bus over PostgreSQL LISTEN/NOTIFY, for deployments of more than one process.

Every process keeps one connection that listens on three channels and hands what arrives to its
local readers, so a publisher needs no knowledge of who reads. Publishers queue their
notifications and one task sends everything that is waiting in a single statement: a round trip
per token would tie the speed of every model call to the database, and its cost is shared by
all the tokens that arrive while it is under way. PostgreSQL drops a notification that repeats
an earlier one of the same transaction, which would eat repeated tokens, so every delta carries
a number that makes it unlike the others.

When the listening connection is lost, notifications are lost with it. It reconnects with
backoff, and then every local reader gets an `Appended` carrying its session's current head, and
`wait_work` returns: readers re-read the log, workers look for work. That `Appended` can arrive
after a newer one, so readers must treat a seq at or below their cursor as nothing new.

Publishing is best effort: a database fault is logged and the item is dropped, because readers
catch up from the log anyway.

`inflight` reads a table that publishers fill from a buffer at most once per flush interval, so
a reader that joins late can miss up to one interval of text until the final event arrives.
The same table holds a row for a call that waits, for an inference slot or for a model server
that failed, until the wait is over or the call ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field

import asyncpg
from asyncpg.pool import PoolAcquireContext, PoolConnectionProxy

from singletree.bus.fanout import Fanout
from singletree.events import WAITING, Appended, BusItem, Delta
from singletree.pgpool import ACQUIRE_TIMEOUT_S, CONNECT_TIMEOUT_S, close_pool, open_pool

log = logging.getLogger(__name__)

_APPENDED = "singletree_appended"  # payload: "<session id> <seq>"
_DELTA = "singletree_delta"  # payload: JSON [session id, kind, call id, text, number, ahead]
_WORK = "singletree_work"  # no payload
LISTEN_APPLICATION_NAME = "singletree-listen"  # names the connection in pg_stat_activity

_NOTIFY_ALL = (
    "SELECT pg_notify(channel, payload)"
    " FROM unnest($1::text[], $2::text[]) AS queued (channel, payload)"
)
_NOTIFY_MAX_BYTES = 7999
_ESCAPED_CHAR_BYTES = 12  # json.dumps writes a character outside the BMP as two \uXXXX escapes
_NUMBER_DIGITS = 20  # room in a payload for the number that tells equal deltas apart
_OUTBOX_MAX = 4096  # notifications waiting for the sender before publishers are made to wait

_POOL_SIZE = 4
_COMMAND_TIMEOUT_S = 10.0
_PING_EVERY_S = 15.0  # a connection that died without closing is noticed within this time
_BACKOFF_MIN_S = 0.1
_BACKOFF_MAX_S = 5.0
_INFLIGHT_TTL_S = 120.0  # output of a call silent for this long belongs to a worker that died
_PURGE_EVERY_S = 60.0

# What a broken or unreachable database raises. TimeoutError is an OSError.
_DATABASE_ERRORS = (OSError, asyncpg.PostgresError, asyncpg.InterfaceError)


@dataclass(slots=True)
class _Call:
    """What one model call has streamed so far, as published by this process."""

    parts: dict[str, list[str]] = field(default_factory=dict)  # kind -> pieces of text
    touched: float = 0.0


def _delta_payloads(session_id: str, delta: Delta, numbers: Iterator[int]) -> list[str]:
    """One payload per notification, cutting long text so each fits PostgreSQL's limit. Each
    takes a number from `numbers`, so no two payloads of a process are the same."""
    empty = [session_id, delta.kind, delta.call_id, "", 0, delta.ahead]
    envelope = len(json.dumps(empty)) + _NUMBER_DIGITS
    size = max(1, (_NOTIFY_MAX_BYTES - envelope) // _ESCAPED_CHAR_BYTES)
    pieces = [delta.text[i : i + size] for i in range(0, len(delta.text), size)] or [""]
    return [
        json.dumps([session_id, delta.kind, delta.call_id, piece, next(numbers), delta.ahead])
        for piece in pieces
    ]


class PostgresBus:
    def __init__(self, dsn: str, pool: asyncpg.Pool[asyncpg.Record], *, flush_s: float) -> None:
        self._dsn = dsn
        self._pool = pool
        self._flush_s = flush_s
        self._fanout = Fanout()
        self._work = asyncio.Event()
        self._listening = asyncio.Event()
        self._calls: dict[tuple[str, str], _Call] = {}  # (session id, call id) -> its output
        # (session id, call id) -> the status of a call of this process that waits
        self._waiting: dict[tuple[str, str], Delta] = {}
        self._unflushed: set[tuple[str, str]] = set()
        self._has_unflushed = asyncio.Event()
        self._inflight_lock = asyncio.Lock()  # keeps a flush from re-adding rows a delete removed
        self._purged_at = time.monotonic()
        self._outbox: list[tuple[str, str]] = []  # (channel, payload), in the order published
        self._outbox_filled = asyncio.Event()
        self._outbox_has_room = asyncio.Event()
        self._delta_numbers = itertools.count()
        self._tasks: list[asyncio.Task[None]] = []

    @classmethod
    async def open(cls, dsn: str, *, flush_s: float = 0.5) -> PostgresBus:
        """Connect and start listening. The database must already be migrated."""
        # The pool's sessions never LISTEN: that is the job of the one connection `_listen` keeps.
        pool = await open_pool(dsn, size=_POOL_SIZE, command_timeout_s=_COMMAND_TIMEOUT_S)
        bus = cls(dsn, pool, flush_s=flush_s)
        bus._tasks = [
            asyncio.create_task(bus._listen()),
            asyncio.create_task(bus._flush_loop()),
            asyncio.create_task(bus._send_loop()),
        ]
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT_S):
                await bus._listening.wait()
        except BaseException:
            await bus.close()
            raise
        return bus

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._fanout.close()
        await close_pool(self._pool)

    def _acquire(self) -> PoolAcquireContext[asyncpg.Record]:
        return self._pool.acquire(timeout=ACQUIRE_TIMEOUT_S)

    # ---- publishing

    async def publish(self, session_id: str, item: BusItem) -> None:
        """Best effort, as the Bus contract allows: a database fault is logged, not raised, so
        it cannot fail the model call or the request whose output this is."""
        try:
            await self._publish(session_id, item)
        except _DATABASE_ERRORS:
            log.warning("bus could not publish; readers catch up from the log", exc_info=True)

    async def notify_work(self) -> None:
        await self._notify(_WORK, "")

    async def _publish(self, session_id: str, item: BusItem) -> None:
        if isinstance(item, Appended):
            await self._notify(_APPENDED, f"{session_id} {item.seq}")
            return
        key = (session_id, item.call_id)
        if item.kind != "status":
            call = self._calls.setdefault(key, _Call())
            call.parts.setdefault(item.kind, []).append(item.text)
            call.touched = time.monotonic()
            self._unflushed.add(key)
            self._has_unflushed.set()
        elif item.text in WAITING:
            self._waiting[key] = item
            self._unflushed.add(key)
            self._has_unflushed.set()
        elif item.text == "done":
            await self._forget(session_id, item.call_id)
        elif key in self._waiting:
            await self._forget(session_id, item.call_id, waiting_only=True)
        for payload in _delta_payloads(session_id, item, self._delta_numbers):
            await self._notify(_DELTA, payload)

    async def _notify(self, channel: str, payload: str) -> None:
        """Queue a notification for the sender. This waits only while the sender is a full
        outbox behind, which slows publishers down to what the database takes."""
        while len(self._outbox) >= _OUTBOX_MAX:
            self._outbox_has_room.clear()
            await self._outbox_has_room.wait()
        self._outbox.append((channel, payload))
        self._outbox_filled.set()

    async def _send_loop(self) -> None:
        """Send what publishers queued: all of it in one statement, in the order published.
        A batch the database does not take is dropped, as any undelivered notification is."""
        while True:
            await self._outbox_filled.wait()
            self._outbox_filled.clear()
            batch, self._outbox = self._outbox, []
            self._outbox_has_room.set()
            try:
                async with self._acquire() as conn:
                    await conn.execute(
                        _NOTIFY_ALL,
                        [channel for channel, _ in batch],
                        [payload for _, payload in batch],
                    )
            except _DATABASE_ERRORS:
                log.warning(
                    "bus could not send %d notifications; readers catch up from the log and "
                    "workers poll",
                    len(batch),
                    exc_info=True,
                )

    # ---- in-flight output

    async def inflight(self, session_id: str) -> Sequence[Delta]:
        """Best effort, like publishing: when the database gives no answer, the reader goes
        without the text so far and still gets the event that ends the call. No traceback is
        logged, because under overload this is what most readers meet."""
        try:
            async with self._acquire() as conn:
                rows = await conn.fetch(
                    "SELECT call_id, kind, text, ahead FROM bus_inflight WHERE session_id = $1"
                    " AND updated_at > clock_timestamp() - make_interval(secs => $2)"
                    " ORDER BY call_id, kind",
                    session_id,
                    _INFLIGHT_TTL_S,
                )
        except _DATABASE_ERRORS as error:
            log.warning("bus could not read in-flight output: %s", type(error).__name__)
            return []
        return [
            Delta(kind=row["kind"], call_id=row["call_id"], text=row["text"], ahead=row["ahead"])
            for row in rows
        ]

    async def _forget(self, session_id: str, call_id: str, *, waiting_only: bool = False) -> None:
        """Drop what readers who join late are told about a call: all of it when the call has
        ended, or only that it waits when the wait is over."""
        key = (session_id, call_id)
        async with self._inflight_lock:
            self._waiting.pop(key, None)
            if not waiting_only:
                self._calls.pop(key, None)
                self._unflushed.discard(key)
            async with self._acquire() as conn:
                await conn.execute(
                    "DELETE FROM bus_inflight WHERE session_id = $1 AND call_id = $2"
                    " AND ($3 OR kind = 'status')",
                    session_id,
                    call_id,
                    not waiting_only,
                )

    async def _flush_loop(self) -> None:
        failing = False  # a database that stays down is reported once, not once per interval
        while True:
            await self._flush_due()
            await asyncio.sleep(self._flush_s)
            try:
                await self._flush()
            except Exception:  # whatever went wrong, later output must still be flushed
                if not failing:
                    log.warning(
                        "bus could not store in-flight output; it will try again", exc_info=True
                    )
                failing = True
            else:
                failing = False

    async def _flush_due(self) -> None:
        """Wait for output to write. While a call waits, wait no longer than one
        purge interval: its row is then written again, as `_store` explains."""
        if not self._waiting:
            await self._has_unflushed.wait()
            return
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(_PURGE_EVERY_S):
                await self._has_unflushed.wait()

    async def _flush(self) -> None:
        """Write the merged text of every call that streamed since the last flush. Calls whose
        text could not be written stay marked, so the next flush writes them."""
        async with self._inflight_lock:
            self._has_unflushed.clear()
            calls, self._unflushed = self._unflushed, set()
            try:
                await self._store(calls)
            except BaseException:
                self._unflushed |= calls
                self._has_unflushed.set()
                raise

    async def _store(self, calls: set[tuple[str, str]]) -> None:
        purge = time.monotonic() - self._purged_at >= _PURGE_EVERY_S
        if purge:
            # A call can wait for longer than the silence that marks the output
            # of a dead worker. Its row is written again before each purge, so it lasts as
            # long as this process says that the call waits.
            calls = calls | self._waiting.keys()
        rows: list[tuple[str, str, str, str, int | None]] = [
            (session_id, call_id, kind, "".join(parts).replace("\x00", "\ufffd"), None)
            for session_id, call_id in calls
            if (call := self._calls.get((session_id, call_id))) is not None
            for kind, parts in call.parts.items()
        ]
        rows += [
            (session_id, call_id, waiting.kind, waiting.text, waiting.ahead)
            for session_id, call_id in calls
            if (waiting := self._waiting.get((session_id, call_id))) is not None
        ]
        async with self._acquire() as conn:
            # Not for no rows (every call since the last flush has ended): asyncpg prepares
            # the statement and then sends nothing more, which leaves the session inside
            # an open transaction, holding a lock on the table, until its next use.
            if rows:
                await conn.executemany(
                    "INSERT INTO bus_inflight (session_id, call_id, kind, text, ahead, updated_at)"
                    " VALUES ($1, $2, $3, $4, $5, clock_timestamp())"
                    " ON CONFLICT (session_id, call_id, kind) DO UPDATE"
                    " SET text = EXCLUDED.text, ahead = EXCLUDED.ahead,"
                    " updated_at = EXCLUDED.updated_at",
                    rows,
                )
            if purge:
                await self._purge(conn)

    async def _purge(self, conn: PoolConnectionProxy[asyncpg.Record]) -> None:
        """Drop the output of calls that never ended: their worker crashed or lost its lease."""
        await conn.execute(
            "DELETE FROM bus_inflight"
            " WHERE updated_at <= clock_timestamp() - make_interval(secs => $1)",
            _INFLIGHT_TTL_S,
        )
        self._purged_at = time.monotonic()
        stale = self._purged_at - _INFLIGHT_TTL_S
        self._calls = {key: call for key, call in self._calls.items() if call.touched > stale}

    # ---- receiving

    def subscribe(self, session_id: str) -> AbstractAsyncContextManager[AsyncIterator[BusItem]]:
        return self._fanout.subscribe(session_id)

    async def wait_work(self, timeout_s: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._work.wait(), timeout_s)
        self._work.clear()

    async def _listen(self) -> None:
        """Keep a listening connection for as long as the bus is open."""
        backoff = _BACKOFF_MIN_S
        while True:
            try:
                await self._listen_until_lost()
            except Exception:  # whatever went wrong, readers need this loop to go on
                log.warning("bus cannot listen; retrying", exc_info=True, extra={"in_s": backoff})
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _BACKOFF_MAX_S)
            else:
                log.warning("bus lost its listening connection; reconnecting")
                backoff = _BACKOFF_MIN_S

    async def _listen_until_lost(self) -> None:
        """Returns when a connection that was listening closes. Raises when it cannot be made
        or stops answering."""
        conn = await asyncpg.connect(
            self._dsn,
            timeout=CONNECT_TIMEOUT_S,
            command_timeout=_COMMAND_TIMEOUT_S,
            server_settings={"application_name": LISTEN_APPLICATION_NAME},
        )
        try:
            lost = asyncio.Event()
            conn.add_termination_listener(lambda _conn: lost.set())
            for channel in (_APPENDED, _DELTA, _WORK):
                await conn.add_listener(channel, self._on_notification)
            await self._catch_up(conn)
            self._listening.set()
            while not lost.is_set():
                try:
                    await asyncio.wait_for(lost.wait(), _PING_EVERY_S)
                except TimeoutError:
                    await conn.execute("SELECT 1")
        finally:
            conn.terminate()

    async def _catch_up(self, conn: asyncpg.Connection[asyncpg.Record]) -> None:
        """Tell local readers and workers to look again: notifications sent before this
        connection listened never reached them."""
        session_ids = self._fanout.session_ids()
        if session_ids:
            rows = await conn.fetch(
                "SELECT id, head_seq FROM sessions WHERE id = ANY($1::text[])", session_ids
            )
            for row in rows:
                self._fanout.deliver(row["id"], Appended(seq=row["head_seq"]))
        self._work.set()

    def _on_notification(
        self,
        _conn: asyncpg.Connection[asyncpg.Record] | PoolConnectionProxy[asyncpg.Record],
        _pid: int,
        channel: str,
        payload: object,
    ) -> None:
        if channel == _WORK:
            self._work.set()
            return
        try:
            item: BusItem
            if channel == _APPENDED:
                session_id, _, seq = str(payload).rpartition(" ")
                item = Appended(seq=int(seq))
            else:
                session_id, kind, call_id, text, _number, ahead = json.loads(str(payload))
                item = Delta(kind=kind, call_id=call_id, text=text, ahead=ahead)
        except (ValueError, TypeError):
            log.warning("bus dropped a malformed notification", extra={"channel": channel})
            return
        self._fanout.deliver(session_id, item)

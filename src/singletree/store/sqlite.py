"""EventStore on SQLite, for a deployment that is one process.

Two connections share the database file in WAL mode. Every write goes through one of them, one
transaction at a time; reads use the other, see only committed data and never wait for a writer.
The writing connection lives on a thread of its own, and a transaction is one call on that
thread, from BEGIN to COMMIT. Sent statement by statement from the event loop, each statement
would wait for the loop to come round to it, and with a busy loop that wait, not SQLite, would
decide how many appends a second the server can make.
Commits survive a crash of the process. With `synchronous = NORMAL` a power failure can drop the
last few commits but cannot corrupt the file.

Leases use the wall clock, not a monotonic one: a lease must keep its meaning when the process
restarts.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import aiosqlite
from pydantic import TypeAdapter

from singletree.events import Event, EventData, SessionConfig, SessionCreated
from singletree.ids import new_id
from singletree.protocols import (
    FIRST_MESSAGE_CHARS,
    ApiKey,
    FamilyMember,
    LeaseLost,
    NotFound,
    RunOutcome,
    SeqConflict,
    SessionRecord,
    SessionStatus,
    Tenant,
    TenantUsage,
)
from singletree.store.keys import hash_secret, new_secret, secret_prefix
from singletree.store.migrations import load_migrations, outstanding
from singletree.store.usage import Counts, counts_of

_BUSY_TIMEOUT_S = 5
_PRAGMAS = f"""
PRAGMA busy_timeout = {_BUSY_TIMEOUT_S * 1000};
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
"""
# The first condition repeats the one of the index `sessions_active` word for word, which is
# what lets SQLite use it; the second leaves out the leases that have run out.
COUNT_ACTIVE = (
    "SELECT count(*) FROM sessions WHERE tenant_id = ?"
    " AND (pending = 1 OR lease_owner IS NOT NULL) AND (pending = 1 OR lease_until > ?)"
)
# Leases queued sessions, longest waiting first, so that no tenant holds more live leases than
# the cap (NULL: any number). A session over its tenant's cap is passed over: it stays queued
# and the sessions of other tenants are leased past it. `leased` counts each tenant's live
# leases; its first condition is that of the index `sessions_active`. `place` is the number
# of live leases the session's tenant would hold if this session and every one of its sessions
# that has waited longer were leased. Every write runs alone, so the count cannot be stale.
# Parameters: the worker, when the lease ends, now, the cap, and how many at most.
CLAIM = """
WITH leased AS (
    SELECT tenant_id, count(*) AS leases FROM sessions
    WHERE (pending = 1 OR lease_owner IS NOT NULL) AND lease_until > :now
    GROUP BY tenant_id
), queued AS (
    SELECT s.id, s.updated_at,
           row_number() OVER (PARTITION BY s.tenant_id ORDER BY s.updated_at, s.id)
               + coalesce(leased.leases, 0) AS place
    FROM sessions AS s LEFT JOIN leased ON leased.tenant_id = s.tenant_id
    WHERE s.pending = 1 AND (s.lease_until IS NULL OR s.lease_until <= :now)
)
UPDATE sessions SET lease_owner = :worker, lease_until = :until WHERE id IN (
    SELECT id FROM queued WHERE :cap IS NULL OR place <= :cap ORDER BY updated_at, id LIMIT :limit
) RETURNING id, updated_at
"""
# Answered from the index `sessions_by_tenant` alone, without reading a session.
COUNT_SESSIONS = "SELECT count(*) FROM sessions WHERE tenant_id = ?"
# `ancestor` goes from the session up to the root, `member` from the root down. In a recursive
# query ORDER BY says which row is taken next and LIMIT how many are, so the walk down goes one
# generation after the other and ends at the limit, however large the family is. SQLite keeps
# the tables of a CROSS JOIN in the order they are written in; with a plain JOIN it read every
# fork of the tenant at each step down.
#
# `asked` names up to two logs for each member, its own and its parent's, and `told` says of
# each what `FamilyMember` promises: the first message after the fork point, and the end of the
# run that answered it. The conditions on `$.type` are those of the indexes `events_messages`,
# `events_deliveries` and `events_run_ends`, word for word, and each leads to the one event that
# is wanted. A U+0000 in a message ends what `substr` returns of it.
#
# Parameters: the tenant, the session, how many at most, and FIRST_MESSAGE_CHARS.
LIST_FAMILY = """
WITH RECURSIVE ancestor (id, parent_id, height) AS (
    SELECT id, parent_id, 0 FROM sessions WHERE id = :session AND tenant_id = :tenant
    UNION ALL
    SELECT parent.id, parent.parent_id, height + 1
    FROM ancestor CROSS JOIN sessions AS parent ON parent.id = ancestor.parent_id
    WHERE parent.tenant_id = :tenant
), member (depth, forked_at, created_at, id) AS MATERIALIZED (
    SELECT * FROM (
        SELECT 0, coalesce(s.forked_at_seq, 0), s.created_at, s.id
        FROM ancestor CROSS JOIN sessions AS s ON s.id = ancestor.id
        ORDER BY height DESC LIMIT 1
    )
    UNION ALL
    SELECT depth + 1, coalesce(fork.forked_at_seq, 0), fork.created_at, fork.id
    FROM member CROSS JOIN sessions AS fork
      ON fork.tenant_id = :tenant AND fork.parent_id = member.id
    ORDER BY 1, 2, 3, 4 LIMIT :limit
), asked (id, own, log_id, forked_at) AS (
    SELECT id, 1, id, forked_at FROM member
    UNION ALL
    SELECT member.id, 0, parent.id, member.forked_at
    FROM member CROSS JOIN sessions AS s ON s.id = member.id
    CROSS JOIN sessions AS parent ON parent.id = s.parent_id AND parent.tenant_id = :tenant
), told (id, own, seq, text, run) AS MATERIALIZED (
    SELECT asked.id, asked.own, message.seq,
        substr(json_extract(message.data, '$.text'), 1, :chars),
        (
            SELECT json_extract(data, '$.status', '$.verified') FROM events
            WHERE session_id = asked.log_id AND json_extract(data, '$.type') = 'run.completed'
              AND seq > (
                SELECT seq FROM events
                WHERE session_id = asked.log_id
                  AND json_extract(data, '$.type') = 'message.delivered'
                  AND json_extract(data, '$.message_id')
                      = json_extract(message.data, '$.message_id')
                  AND seq > message.seq
                ORDER BY seq LIMIT 1
              )
            ORDER BY seq LIMIT 1
        )
    FROM asked CROSS JOIN events AS message ON message.session_id = asked.log_id
     AND message.seq = (
        SELECT seq FROM events
        WHERE session_id = asked.log_id AND json_extract(data, '$.type') = 'user.message'
          AND seq > asked.forked_at
        ORDER BY seq LIMIT 1
     )
)
SELECT s.*, mine.text AS first_message, mine.seq AS first_message_seq,
    mine.run AS first_run, theirs.run AS left_run
FROM member CROSS JOIN sessions AS s ON s.id = member.id
LEFT JOIN told AS mine ON mine.id = member.id AND mine.own = 1
LEFT JOIN told AS theirs ON theirs.id = member.id AND theirs.own = 0
ORDER BY depth, forked_at, s.created_at, s.id
"""
_COUNT_USAGE = """
INSERT INTO tenant_usage (tenant_id, day, sessions, runs, completed, failed, cancelled, stalled,
    budget_exhausted, prompt_tokens, completion_tokens)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (tenant_id, day) DO UPDATE SET
    sessions = sessions + excluded.sessions,
    runs = runs + excluded.runs,
    completed = completed + excluded.completed,
    failed = failed + excluded.failed,
    cancelled = cancelled + excluded.cancelled,
    stalled = stalled + excluded.stalled,
    budget_exhausted = budget_exhausted + excluded.budget_exhausted,
    prompt_tokens = prompt_tokens + excluded.prompt_tokens,
    completion_tokens = completion_tokens + excluded.completion_tokens
"""
_READ_USAGE = """
SELECT coalesce(sum(sessions), 0) AS sessions, coalesce(sum(runs), 0) AS runs,
    coalesce(sum(completed), 0) AS completed, coalesce(sum(failed), 0) AS failed,
    coalesce(sum(cancelled), 0) AS cancelled, coalesce(sum(stalled), 0) AS stalled,
    coalesce(sum(budget_exhausted), 0) AS budget_exhausted,
    coalesce(sum(prompt_tokens), 0) AS prompt_tokens,
    coalesce(sum(completion_tokens), 0) AS completion_tokens
FROM tenant_usage WHERE tenant_id = ? AND day BETWEEN ? AND ?
"""
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_EVENT_DATA: TypeAdapter[EventData] = TypeAdapter(EventData)


def _micros(moment: datetime) -> int:
    return (moment - _EPOCH) // _MICROSECOND


def _moment(micros: int) -> datetime:
    return _EPOCH + micros * _MICROSECOND


def _statements(script: str) -> Iterator[str]:
    """Split a migration into statements, so they can run inside one transaction."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""


def _tenant(row: sqlite3.Row) -> Tenant:
    return Tenant(id=row["id"], name=row["name"], created_at=_moment(row["created_at"]))


def _api_key(row: sqlite3.Row) -> ApiKey:
    return ApiKey(
        id=row["id"],
        tenant_id=row["tenant_id"],
        label=row["label"],
        prefix=row["prefix"],
        created_at=_moment(row["created_at"]),
        last_used_on=row["last_used_on"],
    )


def _event(row: sqlite3.Row) -> Event:
    return Event(
        session_id=row["session_id"],
        seq=row["seq"],
        ts=_moment(row["ts"]),
        data=_EVENT_DATA.validate_json(row["data"]),
    )


def _record(row: sqlite3.Row, now: int) -> SessionRecord:
    status: SessionStatus
    if row["lease_until"] is not None and row["lease_until"] > now:
        status = "running"
    elif row["pending"]:
        status = "queued"
    else:
        status = "waiting" if row["waiting"] else "idle"
    return SessionRecord(
        id=row["id"],
        tenant_id=row["tenant_id"],
        title=row["title"],
        status=status,
        config=SessionConfig.model_validate_json(row["config"]),
        head_seq=row["head_seq"],
        created_at=_moment(row["created_at"]),
        updated_at=_moment(row["updated_at"]),
        parent_id=row["parent_id"],
        forked_at_seq=row["forked_at_seq"],
    )


def _outcome(status_and_verified: str | None) -> RunOutcome | None:
    """From the JSON array that LIST_FAMILY gives for the end of a run."""
    if status_and_verified is None:
        return None
    status, verified = json.loads(status_and_verified)
    return RunOutcome(status=status, verified=verified)


def _member(row: sqlite3.Row, now: int) -> FamilyMember:
    return FamilyMember(
        session=_record(row, now),
        first_message=row["first_message"],
        first_message_seq=row["first_message_seq"],
        first_run=_outcome(row["first_run"]),
        left_run=_outcome(row["left_run"]),
    )


async def _open_reader(path: Path) -> aiosqlite.Connection:
    """Open the reading connection. The writer was opened first, so the file is in WAL mode."""
    db = await aiosqlite.connect(path, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        await db.executescript(_PRAGMAS)
    except BaseException:
        await db.close()
        raise
    return db


def _open_writer(path: Path) -> sqlite3.Connection:
    """Open the writing connection. It belongs to the thread this runs on."""
    db = sqlite3.connect(path, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.executescript(_PRAGMAS)
        # What is deleted is overwritten with zeros. Without this, a deleted session stays
        # readable in the file until its pages happen to be used again.
        db.execute("PRAGMA secure_delete = ON").fetchall()
        _use_wal(db)
    except BaseException:
        db.close()
        raise
    return db


def _use_wal(db: sqlite3.Connection) -> None:
    """Put the file in WAL mode. Connections that open a new file at the same moment find it
    locked in a way SQLite does not wait for, so this retries."""
    deadline = time.monotonic() + _BUSY_TIMEOUT_S
    while True:
        try:
            ((mode,),) = db.execute("PRAGMA journal_mode = WAL").fetchall()
        except sqlite3.OperationalError as error:
            if error.sqlite_errorcode & 0xFF != sqlite3.SQLITE_BUSY:
                raise
            mode = None
        if mode == "wal":
            return
        if time.monotonic() >= deadline:
            raise TimeoutError("the database file stayed locked while it was put in WAL mode")
        time.sleep(0.01)


def _transaction[T](db: sqlite3.Connection, work: Callable[[sqlite3.Connection], T]) -> T:
    """Run `work` between BEGIN and COMMIT. If it raises, what it wrote is rolled back, so the
    connection never carries half an operation into the next one."""
    db.execute("BEGIN IMMEDIATE")
    try:
        result = work(db)
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise
    return result


def _insert_events(
    db: sqlite3.Connection,
    session_id: str,
    ts: datetime,
    first_seq: int,
    events: Sequence[EventData],
) -> None:
    """Store events numbered from `first_seq`. They are serialised here, on the writer's
    thread: a fork or an import stores a whole log at once, and the event loop must not be
    the one to write it out."""
    at = _micros(ts)
    db.executemany(
        "INSERT INTO events (session_id, seq, ts, data) VALUES (?, ?, ?, ?)",
        [
            (session_id, seq, at, data.model_dump_json())
            for seq, data in enumerate(events, start=first_seq)
        ],
    )


def _require_tenant(db: sqlite3.Connection, tenant_id: str) -> None:
    """Writes run one at a time, so what this finds holds until its transaction ends."""
    if db.execute("SELECT 1 FROM tenants WHERE id = ?", (tenant_id,)).fetchone() is None:
        raise NotFound(f"tenant {tenant_id}")


def _count_usage(db: sqlite3.Connection, tenant_id: str, now: datetime, counts: Counts) -> None:
    """Add to what the tenant used today, in the transaction that stores what is counted."""
    db.execute(_COUNT_USAGE, (tenant_id, now.date().isoformat(), *counts))


class SqliteStore:
    def __init__(
        self,
        writer: sqlite3.Connection,
        write_thread: ThreadPoolExecutor,
        reader: aiosqlite.Connection,
        now: Callable[[], datetime],
        max_leased_per_tenant: int | None,
    ) -> None:
        self._writer = writer
        self._write_thread = write_thread  # the only thread that touches `writer`
        self._reader = reader
        self._now = now
        self._max_leased_per_tenant = max_leased_per_tenant

    @classmethod
    async def open(
        cls,
        path: Path,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_leased_per_tenant: int | None = None,
    ) -> SqliteStore:
        """Open the database file, creating it and its directory if needed.
        `max_leased_per_tenant` is how many sessions of one tenant `claim` lets workers hold
        at once; None is any number."""
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        loop = asyncio.get_running_loop()
        write_thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sqlite-writer")
        try:
            writer = await loop.run_in_executor(write_thread, _open_writer, path)
            try:
                reader = await _open_reader(path)
            except BaseException:
                await loop.run_in_executor(write_thread, writer.close)
                raise
        except BaseException:
            write_thread.shutdown(wait=False)
            raise
        return cls(writer, write_thread, reader, now, max_leased_per_tenant)

    async def close(self) -> None:
        try:
            await self._reader.close()
        finally:
            try:
                await self._on_writer(sqlite3.Connection.close)
            finally:
                self._write_thread.shutdown(wait=False)

    async def _on_writer[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Run `work` on the writer's thread, after the writes queued before it. Once queued
        it runs to its end, even if the caller is cancelled while it waits."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._write_thread, work, self._writer)

    async def _transact[T](self, work: Callable[[sqlite3.Connection], T]) -> T:
        """Run `work` on the writer's thread as one transaction."""
        return await self._on_writer(lambda db: _transaction(db, work))

    async def _write(self, sql: str, *parameters: object, **named: object) -> list[sqlite3.Row]:
        """Run one writing statement, which is a transaction by itself. Its placeholders are
        either all `?`, bound in order, or all `:name`."""
        return await self._on_writer(lambda db: db.execute(sql, named or parameters).fetchall())

    async def _read(self, sql: str, *parameters: object, **named: object) -> list[sqlite3.Row]:
        return list(await self._reader.execute_fetchall(sql, named or parameters))

    async def migrate(self) -> None:
        migrations = await asyncio.to_thread(load_migrations, "sqlite")
        applied_at = _micros(self._now())

        def migrate(db: sqlite3.Connection) -> None:
            db.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL"
                ") STRICT"
            )
            rows = db.execute("SELECT version FROM schema_migrations").fetchall()
            applied = {row["version"] for row in rows}
            for migration in outstanding(migrations, applied):
                for statement in _statements(migration.sql):
                    db.execute(statement)
                db.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (migration.version, migration.name, applied_at),
                )

        await self._transact(migrate)

    # ---- tenants and keys

    async def create_tenant(self, name: str) -> Tenant:
        tenant = Tenant(id=new_id("ten"), name=name, created_at=self._now())
        await self._write(
            "INSERT INTO tenants (id, name, created_at) VALUES (?, ?, ?)",
            tenant.id,
            tenant.name,
            _micros(tenant.created_at),
        )
        return tenant

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        rows = await self._read("SELECT * FROM tenants WHERE id = ?", tenant_id)
        return _tenant(rows[0]) if rows else None

    async def get_tenant_by_name(self, name: str) -> Tenant | None:
        rows = await self._read(
            "SELECT * FROM tenants WHERE name = ? ORDER BY created_at, id LIMIT 1", name
        )
        return _tenant(rows[0]) if rows else None

    async def list_tenants(self) -> list[Tenant]:
        rows = await self._read("SELECT * FROM tenants ORDER BY created_at, id")
        return [_tenant(row) for row in rows]

    async def delete_tenant(self, tenant_id: str) -> bool:
        def delete(db: sqlite3.Connection) -> bool:
            _require_tenant(db, tenant_id)
            sessions = db.execute("SELECT 1 FROM sessions WHERE tenant_id = ?", (tenant_id,))
            if sessions.fetchone() is not None:
                return False
            db.execute("DELETE FROM tenant_usage WHERE tenant_id = ?", (tenant_id,))
            # The keys go with the tenant: api_keys refers to it with ON DELETE CASCADE.
            db.execute("DELETE FROM tenants WHERE id = ?", (tenant_id,))
            return True

        return await self._transact(delete)

    async def create_api_key(self, tenant_id: str, *, label: str = "") -> tuple[ApiKey, str]:
        secret = new_secret()
        key = ApiKey(
            id=new_id("key"),
            tenant_id=tenant_id,
            label=label,
            prefix=secret_prefix(secret),
            created_at=self._now(),
        )
        try:
            await self._write(
                "INSERT INTO api_keys (id, tenant_id, label, prefix, secret_hash, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                key.id,
                key.tenant_id,
                key.label,
                key.prefix,
                hash_secret(secret),
                _micros(key.created_at),
            )
        except sqlite3.IntegrityError as error:
            if error.sqlite_errorcode == sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
                raise NotFound(f"tenant {tenant_id}") from None
            raise
        return key, secret

    async def get_api_key(self, key_id: str) -> ApiKey | None:
        rows = await self._read("SELECT * FROM api_keys WHERE id = ?", key_id)
        return _api_key(rows[0]) if rows else None

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        rows = await self._read("SELECT * FROM api_keys WHERE secret_hash = ?", hash_secret(secret))
        today = self._now().date().isoformat()
        if rows and rows[0]["last_used_on"] != today:
            rows = await self._write(
                "UPDATE api_keys SET last_used_on = ? WHERE id = ? RETURNING *",
                today,
                rows[0]["id"],
            )
        return _api_key(rows[0]) if rows else None

    async def revoke_api_key(self, key_id: str) -> None:
        if not await self._write("DELETE FROM api_keys WHERE id = ? RETURNING id", key_id):
            raise NotFound(f"key {key_id}")

    async def list_api_keys(self, tenant_id: str) -> list[ApiKey]:
        rows = await self._read(
            "SELECT * FROM api_keys WHERE tenant_id = ? ORDER BY created_at, id", tenant_id
        )
        return [_api_key(row) for row in rows]

    # ---- sessions

    async def create_session(
        self,
        tenant_id: str,
        config: SessionConfig,
        *,
        title: str = "",
        parent_id: str | None = None,
        forked_at_seq: int | None = None,
        events: Sequence[EventData] = (),
    ) -> SessionRecord:
        now = self._now()
        record = SessionRecord(
            id=new_id("ses"),
            tenant_id=tenant_id,
            title=title,
            status="idle",
            config=config,
            head_seq=1 + len(events),
            created_at=now,
            updated_at=now,
            parent_id=parent_id,
            forked_at_seq=forked_at_seq,
        )
        created = SessionCreated(config=config, parent_id=parent_id, forked_at_seq=forked_at_seq)
        log = (created, *events)
        session = (
            record.id,
            tenant_id,
            title,
            config.model_dump_json(),
            record.head_seq,
            _micros(now),
            _micros(now),
            parent_id,
            forked_at_seq,
        )

        def create(db: sqlite3.Connection) -> None:
            _require_tenant(db, tenant_id)
            db.execute(
                "INSERT INTO sessions (id, tenant_id, title, config, head_seq, created_at,"
                " updated_at, parent_id, forked_at_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                session,
            )
            _insert_events(db, record.id, now, 1, log)
            _count_usage(db, tenant_id, now, Counts(sessions=1))

        await self._transact(create)
        return record

    async def get_session(
        self, session_id: str, *, tenant_id: str | None = None
    ) -> SessionRecord | None:
        rows = await self._read(
            "SELECT * FROM sessions WHERE id = ? AND (? IS NULL OR tenant_id = ?)",
            session_id,
            tenant_id,
            tenant_id,
        )
        return _record(rows[0], _micros(self._now())) if rows else None

    async def list_sessions(
        self, tenant_id: str, *, limit: int = 50, before: str | None = None
    ) -> list[SessionRecord]:
        if before is None:
            rows = await self._read(
                "SELECT * FROM sessions WHERE tenant_id = ? ORDER BY id DESC LIMIT ?",
                tenant_id,
                max(limit, 0),
            )
        else:
            rows = await self._read(
                "SELECT * FROM sessions WHERE tenant_id = ? AND id < ? ORDER BY id DESC LIMIT ?",
                tenant_id,
                before,
                max(limit, 0),
            )
        now = _micros(self._now())
        return [_record(row, now) for row in rows]

    async def count_sessions(self, tenant_id: str) -> int:
        rows = await self._read(COUNT_SESSIONS, tenant_id)
        count: int = rows[0][0]
        return count

    async def list_family(
        self, tenant_id: str, session_id: str, *, limit: int
    ) -> list[FamilyMember]:
        rows = await self._read(
            LIST_FAMILY,
            tenant=tenant_id,
            session=session_id,
            limit=max(limit, 0),
            chars=FIRST_MESSAGE_CHARS,
        )
        now = _micros(self._now())
        return [_member(row, now) for row in rows]

    async def list_idle_sessions(self, before: datetime, *, limit: int) -> list[str]:
        # No index: this is asked once an hour, and an index on `updated_at` would have to be
        # written with every append.
        rows = await self._read(
            "SELECT id FROM sessions WHERE updated_at < ? AND pending = 0"
            " AND (lease_until IS NULL OR lease_until <= ?) ORDER BY updated_at LIMIT ?",
            _micros(before),
            _micros(self._now()),
            limit,
        )
        return [row["id"] for row in rows]

    async def delete_session(self, session_id: str, *, idle_since: datetime | None = None) -> bool:
        now = _micros(self._now())
        asked = {
            "session": session_id,
            "idle_since": None if idle_since is None else _micros(idle_since),
            "now": now,
        }

        def delete(db: sqlite3.Connection) -> bool:
            gone = db.execute(
                "DELETE FROM sessions WHERE id = :session AND (:idle_since IS NULL"
                " OR (updated_at < :idle_since AND pending = 0"
                " AND (lease_until IS NULL OR lease_until <= :now))) RETURNING tenant_id",
                asked,
            ).fetchall()
            for row in gone:
                db.execute(
                    "INSERT INTO deleted_sessions (session_id, tenant_id, deleted_at)"
                    " VALUES (?, ?, ?)",
                    (session_id, row["tenant_id"], now),
                )
            return bool(gone)

        return await self._transact(delete)

    async def list_deleted_sessions(self, tenant_id: str | None = None) -> list[str]:
        rows = await self._read(
            "SELECT session_id FROM deleted_sessions WHERE :tenant IS NULL OR tenant_id = :tenant"
            " ORDER BY deleted_at",
            tenant=tenant_id,
        )
        return [row["session_id"] for row in rows]

    async def forget_session(self, session_id: str) -> None:
        await self._write("DELETE FROM deleted_sessions WHERE session_id = ?", session_id)

    async def set_title(self, session_id: str, title: str) -> None:
        rows = await self._write(
            "UPDATE sessions SET title = ? WHERE id = ? RETURNING id", title, session_id
        )
        if not rows:
            raise NotFound(f"session {session_id}")

    # ---- the log

    async def append(
        self,
        session_id: str,
        events: Sequence[EventData],
        *,
        expected_seq: int | None = None,
        writer: str | None = None,
        wake: bool = False,
        dedupe_key: str | None = None,
    ) -> list[Event]:
        counts = counts_of(events)

        def append(db: sqlite3.Connection) -> list[Event]:
            session = db.execute(
                "SELECT tenant_id, head_seq, lease_owner, lease_until FROM sessions WHERE id = ?",
                (session_id,),
            ).fetchone()
            if session is None:
                raise NotFound(f"session {session_id}")
            head: int = session["head_seq"]
            if dedupe_key is not None:
                earlier = db.execute(
                    "SELECT first_seq, last_seq FROM appends"
                    " WHERE session_id = ? AND dedupe_key = ?",
                    (session_id, dedupe_key),
                ).fetchone()
                if earlier is not None:
                    repeated = db.execute(
                        "SELECT * FROM events WHERE session_id = ? AND seq BETWEEN ? AND ?"
                        " ORDER BY seq",
                        (session_id, earlier["first_seq"], earlier["last_seq"]),
                    )
                    return [_event(row) for row in repeated]
            now = self._now()
            if writer is not None and not (
                session["lease_owner"] == writer and session["lease_until"] > _micros(now)
            ):
                raise LeaseLost(session_id)
            if expected_seq is not None and expected_seq != head:
                raise SeqConflict(head)
            stored = [
                Event(session_id=session_id, seq=seq, ts=now, data=data)
                for seq, data in enumerate(events, start=head + 1)
            ]
            _insert_events(db, session_id, now, head + 1, events)
            db.execute(
                "UPDATE sessions SET head_seq = ?, updated_at = ?, pending = pending OR ?"
                " WHERE id = ?",
                (head + len(stored), _micros(now), wake, session_id),
            )
            if dedupe_key is not None:
                db.execute(
                    "INSERT INTO appends (session_id, dedupe_key, first_seq, last_seq)"
                    " VALUES (?, ?, ?, ?)",
                    (session_id, dedupe_key, head + 1, head + len(stored)),
                )
            if counts is not None:
                _count_usage(db, session["tenant_id"], now, counts)
            return stored

        return await self._transact(append)

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        rows = await self._read(
            "SELECT * FROM events WHERE session_id = ? AND seq > ? ORDER BY seq LIMIT ?",
            session_id,
            after_seq,
            -1 if limit is None else max(limit, 0),
        )
        if not rows and not await self._read("SELECT 1 FROM sessions WHERE id = ?", session_id):
            raise NotFound(f"session {session_id}")
        return [_event(row) for row in rows]

    # ---- work queue

    async def claim(self, worker_id: str, *, lease_s: float, limit: int = 1) -> list[str]:
        now = self._now()
        rows = await self._write(
            CLAIM,
            worker=worker_id,
            until=_micros(now + timedelta(seconds=lease_s)),
            now=_micros(now),
            cap=self._max_leased_per_tenant,
            limit=max(limit, 0),
        )
        return [row["id"] for row in sorted(rows, key=lambda r: (r["updated_at"], r["id"]))]

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        rows = await self._write(
            "UPDATE sessions SET lease_until = ? WHERE id = ? AND lease_owner = ? RETURNING id",
            _micros(self._now() + timedelta(seconds=lease_s)),
            session_id,
            worker_id,
        )
        return bool(rows)

    async def release(
        self, session_id: str, worker_id: str, *, seen_seq: int, waiting: bool = False
    ) -> None:
        await self._write(
            "UPDATE sessions SET lease_owner = NULL, lease_until = NULL,"
            " pending = head_seq > ?, waiting = ? AND head_seq <= ?"
            " WHERE id = ? AND lease_owner = ?",
            seen_seq,
            waiting,
            seen_seq,
            session_id,
            worker_id,
        )

    async def count_active(self, tenant_id: str) -> int:
        rows = await self._read(COUNT_ACTIVE, tenant_id, _micros(self._now()))
        count: int = rows[0][0]
        return count

    async def read_usage(self, tenant_id: str, *, since: date, until: date) -> TenantUsage:
        rows = await self._read(_READ_USAGE, tenant_id, since.isoformat(), until.isoformat())
        return TenantUsage(**dict(rows[0]))

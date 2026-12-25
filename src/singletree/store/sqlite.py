"""EventStore on SQLite, for a deployment that is one process.

Two connections share the database file in WAL mode. Every write goes through one of them, one
transaction at a time; reads use the other, see only committed data and never wait for a writer.
Commits survive a crash of the process. With `synchronous = NORMAL` a power failure can drop the
last few commits but cannot corrupt the file.

Leases use the wall clock, not a monotonic one: a lease must keep its meaning when the process
restarts.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
from pydantic import TypeAdapter

from singletree.events import Event, EventData, SessionConfig, SessionCreated
from singletree.ids import new_id
from singletree.protocols import (
    ApiKey,
    LeaseLost,
    NotFound,
    SeqConflict,
    SessionRecord,
    SessionStatus,
    Tenant,
)
from singletree.store.keys import hash_secret, new_secret, secret_prefix
from singletree.store.migrations import load_migrations

_BUSY_TIMEOUT_S = 5
_PRAGMAS = f"""
PRAGMA busy_timeout = {_BUSY_TIMEOUT_S * 1000};
PRAGMA synchronous = NORMAL;
PRAGMA foreign_keys = ON;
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


async def _connect(path: Path) -> aiosqlite.Connection:
    db = await aiosqlite.connect(path, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        await db.executescript(_PRAGMAS)
        await _use_wal(db)
    except BaseException:
        await db.close()
        raise
    return db


async def _use_wal(db: aiosqlite.Connection) -> None:
    """Put the file in WAL mode. Connections that open a new file at the same moment find it
    locked in a way SQLite does not wait for, so this retries."""
    async with asyncio.timeout(_BUSY_TIMEOUT_S):
        while True:
            try:
                ((mode,),) = await db.execute_fetchall("PRAGMA journal_mode = WAL")
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode & 0xFF != sqlite3.SQLITE_BUSY:
                    raise
                mode = None
            if mode == "wal":
                return
            await asyncio.sleep(0.01)


async def _insert_events(db: aiosqlite.Connection, events: Sequence[Event]) -> None:
    await db.executemany(
        "INSERT INTO events (session_id, seq, ts, data) VALUES (?, ?, ?, ?)",
        [(e.session_id, e.seq, _micros(e.ts), e.data.model_dump_json()) for e in events],
    )


class SqliteStore:
    def __init__(
        self,
        writer: aiosqlite.Connection,
        reader: aiosqlite.Connection,
        now: Callable[[], datetime],
    ) -> None:
        self._writer = writer
        self._reader = reader
        self._now = now
        self._write_lock = asyncio.Lock()

    @classmethod
    async def open(
        cls, path: Path, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> SqliteStore:
        """Open the database file, creating it and its directory if needed."""
        await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
        writer = await _connect(path)
        try:
            reader = await _connect(path)
        except BaseException:
            await writer.close()
            raise
        return cls(writer, reader, now)

    async def close(self) -> None:
        try:
            await self._reader.close()
        finally:
            await self._writer.close()

    @contextlib.asynccontextmanager
    async def _transaction(self) -> AsyncIterator[aiosqlite.Connection]:
        """A write transaction. Any exit by exception, cancellation included, rolls it back, so
        the connection never carries half an operation into the next one."""
        async with self._write_lock:
            try:
                await self._writer.execute("BEGIN IMMEDIATE")
                yield self._writer
                await self._writer.commit()
            except BaseException:
                await self._writer.rollback()
                raise

    async def _write(self, sql: str, *parameters: object) -> list[sqlite3.Row]:
        """Run one writing statement, which is a transaction by itself."""
        async with self._write_lock:
            return list(await self._writer.execute_fetchall(sql, parameters))

    async def _read(self, sql: str, *parameters: object) -> list[sqlite3.Row]:
        return list(await self._reader.execute_fetchall(sql, parameters))

    async def migrate(self) -> None:
        migrations = await asyncio.to_thread(load_migrations, "sqlite")
        async with self._transaction() as db:
            await db.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL"
                ") STRICT"
            )
            rows = await db.execute_fetchall("SELECT version FROM schema_migrations")
            applied = {row["version"] for row in rows}
            for migration in migrations:
                if migration.version in applied:
                    continue
                for statement in _statements(migration.sql):
                    await db.execute(statement)
                await db.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (migration.version, migration.name, _micros(self._now())),
                )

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

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        rows = await self._read("SELECT * FROM api_keys WHERE secret_hash = ?", hash_secret(secret))
        if not rows:
            return None
        row = rows[0]
        return ApiKey(
            id=row["id"],
            tenant_id=row["tenant_id"],
            label=row["label"],
            prefix=row["prefix"],
            created_at=_moment(row["created_at"]),
        )

    async def revoke_api_key(self, key_id: str) -> None:
        await self._write("DELETE FROM api_keys WHERE id = ?", key_id)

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
        log = [
            Event(session_id=record.id, seq=seq, ts=now, data=data)
            for seq, data in enumerate((created, *events), start=1)
        ]
        async with self._transaction() as db:
            await db.execute(
                "INSERT INTO sessions (id, tenant_id, title, config, head_seq, created_at,"
                " updated_at, parent_id, forked_at_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    record.id,
                    tenant_id,
                    title,
                    config.model_dump_json(),
                    record.head_seq,
                    _micros(now),
                    _micros(now),
                    parent_id,
                    forked_at_seq,
                ),
            )
            await _insert_events(db, log)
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

    async def delete_session(self, session_id: str) -> None:
        await self._write("DELETE FROM sessions WHERE id = ?", session_id)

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
        async with self._transaction() as db:
            rows = list(
                await db.execute_fetchall(
                    "SELECT head_seq, lease_owner, lease_until FROM sessions WHERE id = ?",
                    (session_id,),
                )
            )
            if not rows:
                raise NotFound(f"session {session_id}")
            session = rows[0]
            head: int = session["head_seq"]
            if dedupe_key is not None:
                earlier = list(
                    await db.execute_fetchall(
                        "SELECT first_seq, last_seq FROM appends"
                        " WHERE session_id = ? AND dedupe_key = ?",
                        (session_id, dedupe_key),
                    )
                )
                if earlier:
                    repeated = await db.execute_fetchall(
                        "SELECT * FROM events WHERE session_id = ? AND seq BETWEEN ? AND ?"
                        " ORDER BY seq",
                        (session_id, earlier[0]["first_seq"], earlier[0]["last_seq"]),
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
            await _insert_events(db, stored)
            await db.execute(
                "UPDATE sessions SET head_seq = ?, updated_at = ?, pending = pending OR ?"
                " WHERE id = ?",
                (head + len(stored), _micros(now), wake, session_id),
            )
            if dedupe_key is not None:
                await db.execute(
                    "INSERT INTO appends (session_id, dedupe_key, first_seq, last_seq)"
                    " VALUES (?, ?, ?, ?)",
                    (session_id, dedupe_key, head + 1, head + len(stored)),
                )
            return stored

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
            "UPDATE sessions SET lease_owner = ?, lease_until = ? WHERE id IN ("
            "SELECT id FROM sessions WHERE pending = 1"
            " AND (lease_until IS NULL OR lease_until <= ?) ORDER BY updated_at, id LIMIT ?"
            ") RETURNING id, updated_at",
            worker_id,
            _micros(now + timedelta(seconds=lease_s)),
            _micros(now),
            max(limit, 0),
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
        rows = await self._read(
            "SELECT count(*) FROM sessions WHERE tenant_id = ?"
            " AND (pending = 1 OR lease_until > ?)",
            tenant_id,
            _micros(self._now()),
        )
        count: int = rows[0][0]
        return count

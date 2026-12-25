"""EventStore on PostgreSQL, for any number of api and worker processes on one database.

`append` locks the session's row, so appends to one session queue behind each other and seqs
stay gapless, while appends to different sessions never wait for each other. `claim` skips the
rows another worker has locked instead of waiting for them. Every time, lease expiry included,
is read from the database clock, so processes whose clocks differ agree on who holds a lease.

PostgreSQL cannot store the character U+0000 in text or jsonb, and tool output can contain it.
It is stored as U+FFFD, and `append` returns the events as stored.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from datetime import datetime

import asyncpg
from asyncpg.pool import PoolAcquireContext, PoolConnectionProxy
from pydantic import JsonValue, TypeAdapter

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

_CONNECT_TIMEOUT_S = 10.0
_ACQUIRE_TIMEOUT_S = 10.0
_COMMAND_TIMEOUT_S = 30.0
_MIGRATION_TIMEOUT_S = 600.0
_CLOSE_TIMEOUT_S = 10.0
_MIGRATION_LOCK = 0x53696E676C657472  # advisory lock key: one migrating process per database
_EVENT_DATA: TypeAdapter[EventData] = TypeAdapter(EventData)


def _without_nul(text: str) -> str:
    return text.replace("\x00", "\ufffd")


def _json_without_nul(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return _without_nul(value)
    if isinstance(value, list):
        return [_json_without_nul(item) for item in value]
    if isinstance(value, dict):
        return {_without_nul(key): _json_without_nul(item) for key, item in value.items()}
    return value


def _jsonb(document: str) -> str:
    """The JSON document in a form jsonb accepts."""
    if "\\u0000" not in document:
        return document
    return json.dumps(_json_without_nul(json.loads(document)), ensure_ascii=False)


def _storable(data: EventData) -> tuple[EventData, str]:
    """The event as it will read back, and its JSON."""
    original = data.model_dump_json()
    document = _jsonb(original)
    return (data if document == original else _EVENT_DATA.validate_json(document)), document


async def _init_connection(conn: asyncpg.Connection[asyncpg.Record]) -> None:
    """Make every text parameter (titles, names, ids taken from requests) storable too."""
    await conn.set_type_codec(
        "text", schema="pg_catalog", encoder=_without_nul, decoder=str, format="text"
    )


def _tenant(row: asyncpg.Record) -> Tenant:
    return Tenant(id=row["id"], name=row["name"], created_at=row["created_at"])


def _api_key(row: asyncpg.Record) -> ApiKey:
    return ApiKey(
        id=row["id"],
        tenant_id=row["tenant_id"],
        label=row["label"],
        prefix=row["prefix"],
        created_at=row["created_at"],
    )


def _record(row: asyncpg.Record) -> SessionRecord:
    status: SessionStatus
    if row["leased"]:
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
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        parent_id=row["parent_id"],
        forked_at_seq=row["forked_at_seq"],
    )


def _event(session_id: str, row: asyncpg.Record) -> Event:
    return Event(
        session_id=session_id,
        seq=row["seq"],
        ts=row["ts"],
        data=_EVENT_DATA.validate_json(row["data"]),
    )


async def _insert_events(
    conn: PoolConnectionProxy[asyncpg.Record],
    session_id: str,
    head_seq: int,
    ts: datetime,
    documents: Sequence[str],
) -> None:
    if documents:
        await conn.execute(
            "INSERT INTO events (session_id, seq, ts, data)"
            " SELECT $1, $2 + position, $3, document::jsonb"
            " FROM unnest($4::text[]) WITH ORDINALITY AS new (document, position)",
            session_id,
            head_seq,
            ts,
            documents,
        )


class PostgresStore:
    def __init__(self, pool: asyncpg.Pool[asyncpg.Record]) -> None:
        self._pool = pool

    @classmethod
    async def open(cls, dsn: str, *, pool_size: int = 10) -> PostgresStore:
        """Connect. `pool_size` caps this process's connections; keep the sum over all
        processes under the server's `max_connections`."""
        pool = await asyncpg.create_pool(
            dsn,
            min_size=1,
            max_size=pool_size,
            timeout=_CONNECT_TIMEOUT_S,
            command_timeout=_COMMAND_TIMEOUT_S,
            init=_init_connection,
        )
        return cls(pool)

    async def close(self) -> None:
        try:
            async with asyncio.timeout(_CLOSE_TIMEOUT_S):
                await self._pool.close()
        except TimeoutError:
            self._pool.terminate()

    def _acquire(self) -> PoolAcquireContext[asyncpg.Record]:
        return self._pool.acquire(timeout=_ACQUIRE_TIMEOUT_S)

    async def _fetch(self, query: str, *args: object) -> list[asyncpg.Record]:
        async with self._acquire() as conn:
            return await conn.fetch(query, *args)

    async def _fetchrow(self, query: str, *args: object) -> asyncpg.Record | None:
        async with self._acquire() as conn:
            return await conn.fetchrow(query, *args)

    async def migrate(self) -> None:
        migrations = await asyncio.to_thread(load_migrations, "postgres")
        async with self._acquire() as conn, conn.transaction():
            await conn.execute(
                "SELECT pg_advisory_xact_lock($1)", _MIGRATION_LOCK, timeout=_MIGRATION_TIMEOUT_S
            )
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
                " applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())"
            )
            rows = await conn.fetch("SELECT version FROM schema_migrations")
            applied = {row["version"] for row in rows}
            for migration in migrations:
                if migration.version in applied:
                    continue
                await conn.execute(migration.sql, timeout=_MIGRATION_TIMEOUT_S)
                await conn.execute(
                    "INSERT INTO schema_migrations (version, name) VALUES ($1, $2)",
                    migration.version,
                    migration.name,
                )

    # ---- tenants and keys

    async def create_tenant(self, name: str) -> Tenant:
        row = await self._fetchrow(
            "INSERT INTO tenants (id, name) VALUES ($1, $2) RETURNING *", new_id("ten"), name
        )
        assert row is not None
        return _tenant(row)

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        row = await self._fetchrow("SELECT * FROM tenants WHERE id = $1", tenant_id)
        return None if row is None else _tenant(row)

    async def create_api_key(self, tenant_id: str, *, label: str = "") -> tuple[ApiKey, str]:
        secret = new_secret()
        try:
            row = await self._fetchrow(
                "INSERT INTO api_keys (id, tenant_id, label, prefix, secret_hash)"
                " VALUES ($1, $2, $3, $4, $5) RETURNING *",
                new_id("key"),
                tenant_id,
                label,
                secret_prefix(secret),
                hash_secret(secret),
            )
        except asyncpg.ForeignKeyViolationError:
            raise NotFound(f"tenant {tenant_id}") from None
        assert row is not None
        return _api_key(row), secret

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        row = await self._fetchrow(
            "SELECT * FROM api_keys WHERE secret_hash = $1", hash_secret(secret)
        )
        return None if row is None else _api_key(row)

    async def revoke_api_key(self, key_id: str) -> None:
        await self._fetch("DELETE FROM api_keys WHERE id = $1", key_id)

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
        session_id = new_id("ses")
        created = SessionCreated(config=config, parent_id=parent_id, forked_at_seq=forked_at_seq)
        documents = [_storable(data)[1] for data in (created, *events)]
        async with self._acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "INSERT INTO sessions (id, tenant_id, title, config, head_seq, parent_id,"
                " forked_at_seq) VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)"
                " RETURNING *, FALSE AS leased",
                session_id,
                tenant_id,
                title,
                _jsonb(config.model_dump_json()),
                len(documents),
                parent_id,
                forked_at_seq,
            )
            assert row is not None
            await _insert_events(conn, session_id, 0, row["created_at"], documents)
        return _record(row)

    async def get_session(
        self, session_id: str, *, tenant_id: str | None = None
    ) -> SessionRecord | None:
        row = await self._fetchrow(
            "SELECT *, lease_until > clock_timestamp() AS leased FROM sessions"
            " WHERE id = $1 AND ($2::text IS NULL OR tenant_id = $2)",
            session_id,
            tenant_id,
        )
        return None if row is None else _record(row)

    async def list_sessions(
        self, tenant_id: str, *, limit: int = 50, before: str | None = None
    ) -> list[SessionRecord]:
        if before is None:
            rows = await self._fetch(
                "SELECT *, lease_until > clock_timestamp() AS leased FROM sessions"
                " WHERE tenant_id = $1 ORDER BY id DESC LIMIT $2",
                tenant_id,
                limit,
            )
        else:
            rows = await self._fetch(
                "SELECT *, lease_until > clock_timestamp() AS leased FROM sessions"
                " WHERE tenant_id = $1 AND id < $3 ORDER BY id DESC LIMIT $2",
                tenant_id,
                limit,
                before,
            )
        return [_record(row) for row in rows]

    async def delete_session(self, session_id: str) -> None:
        await self._fetch("DELETE FROM sessions WHERE id = $1", session_id)

    async def set_title(self, session_id: str, title: str) -> None:
        row = await self._fetchrow(
            "UPDATE sessions SET title = $2 WHERE id = $1 RETURNING id", session_id, title
        )
        if row is None:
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
        storable = [_storable(data) for data in events]
        async with self._acquire() as conn, conn.transaction():
            session = await conn.fetchrow(
                "SELECT head_seq,"
                " COALESCE(lease_owner = $2 AND lease_until > clock_timestamp(), FALSE) AS leased"
                " FROM sessions WHERE id = $1 FOR UPDATE",
                session_id,
                writer,
            )
            if session is None:
                raise NotFound(f"session {session_id}")
            head: int = session["head_seq"]
            if dedupe_key is not None:
                # A statement of its own on purpose: it starts after the row lock is held, so it
                # sees the append a concurrent retry committed while this one waited.
                earlier = await conn.fetchrow(
                    "SELECT first_seq, last_seq FROM appends"
                    " WHERE session_id = $1 AND dedupe_key = $2",
                    session_id,
                    dedupe_key,
                )
                if earlier is not None:
                    repeated = await conn.fetch(
                        "SELECT seq, ts, data FROM events"
                        " WHERE session_id = $1 AND seq BETWEEN $2 AND $3 ORDER BY seq",
                        session_id,
                        earlier["first_seq"],
                        earlier["last_seq"],
                    )
                    return [_event(session_id, row) for row in repeated]
            if writer is not None and not session["leased"]:
                raise LeaseLost(session_id)
            if expected_seq is not None and expected_seq != head:
                raise SeqConflict(head)
            ts: datetime = await conn.fetchval(
                "UPDATE sessions SET head_seq = head_seq + $2, updated_at = clock_timestamp(),"
                " pending = pending OR $3 WHERE id = $1 RETURNING updated_at",
                session_id,
                len(storable),
                wake,
            )
            await _insert_events(conn, session_id, head, ts, [doc for _, doc in storable])
            if dedupe_key is not None:
                await conn.execute(
                    "INSERT INTO appends (session_id, dedupe_key, first_seq, last_seq)"
                    " VALUES ($1, $2, $3, $4)",
                    session_id,
                    dedupe_key,
                    head + 1,
                    head + len(storable),
                )
        return [
            Event(session_id=session_id, seq=seq, ts=ts, data=data)
            for seq, (data, _) in enumerate(storable, start=head + 1)
        ]

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        async with self._acquire() as conn:
            rows = await conn.fetch(
                "SELECT seq, ts, data FROM events WHERE session_id = $1 AND seq > $2"
                " ORDER BY seq LIMIT $3",
                session_id,
                after_seq,
                limit,
            )
            if not rows and not await conn.fetchval(
                "SELECT TRUE FROM sessions WHERE id = $1", session_id
            ):
                raise NotFound(f"session {session_id}")
        return [_event(session_id, row) for row in rows]

    # ---- work queue

    async def claim(self, worker_id: str, *, lease_s: float, limit: int = 1) -> list[str]:
        rows = await self._fetch(
            "WITH claimable AS MATERIALIZED ("
            "SELECT id FROM sessions"
            " WHERE pending AND (lease_until IS NULL OR lease_until <= clock_timestamp())"
            " ORDER BY updated_at, id LIMIT $3 FOR UPDATE SKIP LOCKED"
            ") UPDATE sessions"
            " SET lease_owner = $1, lease_until = clock_timestamp() + make_interval(secs => $2)"
            " FROM claimable WHERE sessions.id = claimable.id"
            " RETURNING sessions.id, sessions.updated_at",
            worker_id,
            lease_s,
            limit,
        )
        return [row["id"] for row in sorted(rows, key=lambda r: (r["updated_at"], r["id"]))]

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        row = await self._fetchrow(
            "UPDATE sessions SET lease_until = clock_timestamp() + make_interval(secs => $3)"
            " WHERE id = $1 AND lease_owner = $2 RETURNING id",
            session_id,
            worker_id,
            lease_s,
        )
        return row is not None

    async def release(
        self, session_id: str, worker_id: str, *, seen_seq: int, waiting: bool = False
    ) -> None:
        await self._fetch(
            "UPDATE sessions SET lease_owner = NULL, lease_until = NULL,"
            " pending = head_seq > $3, waiting = $4 AND head_seq <= $3"
            " WHERE id = $1 AND lease_owner = $2",
            session_id,
            worker_id,
            seen_seq,
            waiting,
        )

    async def count_active(self, tenant_id: str) -> int:
        row = await self._fetchrow(
            "SELECT count(*) AS active FROM sessions WHERE tenant_id = $1"
            " AND (pending OR lease_owner IS NOT NULL)"
            " AND (pending OR lease_until > clock_timestamp())",
            tenant_id,
        )
        assert row is not None
        active: int = row["active"]
        return active

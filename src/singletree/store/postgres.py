"""EventStore on PostgreSQL, for any number of api and worker processes on one database.

An operation is one statement and so one round trip, except `migrate`, an `append` that
repeats a dedupe key and a `read` that finds nothing. `append` calls the SQL function
`append_events` from the schema, which locks the session's row: appends to one session queue
behind each other and seqs stay gapless, while appends to different sessions never wait for
each other. `claim` calls `claim_sessions`: claims of different workers run one after the
other, which keeps the cap on a tenant's leased sessions exact, and a claim skips a row an
append has locked instead of waiting for it. Every
time, lease expiry included, is read from the database clock, so processes whose clocks differ
agree on who holds a lease.

PostgreSQL cannot store the character U+0000 in text or jsonb, and tool output can contain it.
It is stored as U+FFFD. jsonb also keeps the keys of an object in an order of its own, and the
arguments of a tool call are shown to the model in the order the engine holds them. `append`
therefore returns the events as a later `read` will: the prompt, and the server's cache of its
prefix, must not depend on whether a worker has just stored a call or has read it back.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Sequence

import asyncpg
from asyncpg.pool import PoolConnectionProxy
from pydantic import JsonValue, TypeAdapter

from singletree.events import Event, EventData, RunStatus, SessionConfig, SessionCreated
from singletree.ids import new_id
from singletree.metrics import Metrics
from singletree.offloop import off_loop
from singletree.pgpool import ACQUIRE_TIMEOUT_S, close_pool, open_pool
from singletree.protocols import (
    FIRST_MESSAGE_CHARS,
    ApiKey,
    FamilyMember,
    LeaseLost,
    NotFound,
    Overloaded,
    RunOutcome,
    SeqConflict,
    SessionRecord,
    SessionStatus,
    Tenant,
)
from singletree.store.keys import hash_secret, new_secret, secret_prefix
from singletree.store.migrations import load_migrations, outstanding

_OVERLOADED_RETRY_S = 5.0  # what a caller that found every connection busy is told to wait
_COMMAND_TIMEOUT_S = 30.0
_MIGRATION_TIMEOUT_S = 600.0
_MIGRATION_LOCK = 0x53696E676C657472  # advisory lock key: one migrating process per database
_EVENT_DATA: TypeAdapter[EventData] = TypeAdapter(EventData)
# `ancestor` goes from the session up to the root, `member` from the root down, one generation
# after the other. The walk down reads the index `sessions_by_parent` for the whole family,
# which the limit on a tenant's sessions bounds; the logs are looked into only for the sessions
# that are returned.
#
# `asked` names up to two logs for each of those, its own and its parent's, and `told` puts in
# one row what `FamilyMember` promises of the two: the first message after the fork point, and
# the end of the run that answered it. The indexes `events_messages`, `events_deliveries` and
# `events_run_ends` each lead to the one event that is wanted. All of it hangs on the row of the
# session, by LATERAL: joined to the list as a table of its own it was compared row by row,
# because PostgreSQL takes a list of unknown length for a short one.
#
# Parameters: $1 the tenant, $2 the session, $3 how many at most, $4 FIRST_MESSAGE_CHARS.
_LIST_FAMILY = """
WITH RECURSIVE ancestor (id, parent_id, height) AS (
    SELECT id, parent_id, 0 FROM sessions WHERE id = $2 AND tenant_id = $1
    UNION ALL
    SELECT parent.id, parent.parent_id, height + 1
    FROM ancestor JOIN sessions AS parent ON parent.id = ancestor.parent_id
    WHERE parent.tenant_id = $1
), member (id, depth) AS (
    (SELECT id, 0 FROM ancestor ORDER BY height DESC LIMIT 1)
    UNION ALL
    SELECT fork.id, depth + 1
    FROM member JOIN sessions AS fork ON fork.tenant_id = $1 AND fork.parent_id = member.id
), nearest AS (
    SELECT s.*, depth, COALESCE(s.forked_at_seq, 0) AS forked_at
    FROM member JOIN sessions AS s ON s.id = member.id
    ORDER BY depth, forked_at, s.created_at, s.id LIMIT $3
)
SELECT nearest.*, lease_until > clock_timestamp() AS leased, told.*
FROM nearest CROSS JOIN LATERAL (
    SELECT max(message.text) FILTER (WHERE own) AS first_message,
           max(message.seq) FILTER (WHERE own) AS first_message_seq,
           max(run.status) FILTER (WHERE own) AS first_status,
           bool_or(run.verified) FILTER (WHERE own) AS first_verified,
           max(run.status) FILTER (WHERE NOT own) AS left_status,
           bool_or(run.verified) FILTER (WHERE NOT own) AS left_verified
    FROM (VALUES
        (TRUE, nearest.id),
        (FALSE, (SELECT id FROM sessions WHERE id = nearest.parent_id AND tenant_id = $1))
    ) AS asked (own, log_id)
    JOIN LATERAL (
        SELECT seq, left(data ->> 'text', $4) AS text, data ->> 'message_id' AS message_id
        FROM events
        WHERE session_id = asked.log_id AND data ->> 'type' = 'user.message'
          AND seq > nearest.forked_at
        ORDER BY seq LIMIT 1
    ) AS message ON TRUE
    LEFT JOIN LATERAL (
        SELECT seq FROM events
        WHERE session_id = asked.log_id AND data ->> 'type' = 'message.delivered'
          AND md5(data ->> 'message_id') = md5(message.message_id) AND seq > message.seq
        ORDER BY seq LIMIT 1
    ) AS delivered ON TRUE
    LEFT JOIN LATERAL (
        SELECT data ->> 'status' AS status, (data ->> 'verified')::boolean AS verified
        FROM events
        WHERE session_id = asked.log_id AND data ->> 'type' = 'run.completed'
          AND seq > delivered.seq
        ORDER BY seq LIMIT 1
    ) AS run ON TRUE
) AS told
ORDER BY depth, forked_at, nearest.created_at, nearest.id
"""


def _without_nul(text: str) -> str:
    return text.replace("\x00", "\ufffd")


def _as_stored(value: JsonValue) -> JsonValue:
    """The value as jsonb gives it back: U+0000 replaced, and the keys of every object in
    jsonb's order, which is shorter keys first and keys of one length by their bytes."""
    if isinstance(value, str):
        return _without_nul(value)
    if isinstance(value, list):
        return [_as_stored(item) for item in value]
    if isinstance(value, dict):
        cleaned = {_without_nul(key): _as_stored(item) for key, item in value.items()}
        return dict(sorted(cleaned.items(), key=_jsonb_key_order))
    return value


def _jsonb_key_order(item: tuple[str, JsonValue]) -> tuple[int, bytes]:
    key = item[0].encode()
    return len(key), key


def _jsonb(document: str) -> str:
    """The JSON document as jsonb stores it."""
    return json.dumps(_as_stored(json.loads(document)), ensure_ascii=False)


def _storable(data: EventData) -> tuple[EventData, str]:
    """The event as it will read back, and its JSON."""
    document = _jsonb(data.model_dump_json())
    return _EVENT_DATA.validate_json(document), document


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


def _outcome(status: RunStatus | None, verified: bool | None) -> RunOutcome | None:
    return None if status is None else RunOutcome(status=status, verified=verified)


def _member(row: asyncpg.Record) -> FamilyMember:
    return FamilyMember(
        session=_record(row),
        first_message=row["first_message"],
        first_message_seq=row["first_message_seq"],
        first_run=_outcome(row["first_status"], row["first_verified"]),
        left_run=_outcome(row["left_status"], row["left_verified"]),
    )


def _event(session_id: str, row: asyncpg.Record) -> Event:
    return Event(
        session_id=session_id,
        seq=row["seq"],
        ts=row["ts"],
        data=_EVENT_DATA.validate_json(row["data"]),
    )


async def migrate_schema(
    conn: asyncpg.Connection[asyncpg.Record] | PoolConnectionProxy[asyncpg.Record],
    *,
    upto: int | None = None,
) -> None:
    """Bring the schema to version `upto`, or to the newest one this build knows, as part of
    the transaction the caller has open. Raises SchemaTooNew."""
    migrations = await asyncio.to_thread(load_migrations, "postgres")
    await conn.execute(
        "SELECT pg_advisory_xact_lock($1)", _MIGRATION_LOCK, timeout=_MIGRATION_TIMEOUT_S
    )
    await conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL,"
        " applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())"
    )
    rows = await conn.fetch("SELECT version FROM schema_migrations")
    for migration in outstanding(migrations, {row["version"] for row in rows}):
        if upto is not None and migration.version > upto:
            break
        await conn.execute(migration.sql, timeout=_MIGRATION_TIMEOUT_S)
        await conn.execute(
            "INSERT INTO schema_migrations (version, name) VALUES ($1, $2)",
            migration.version,
            migration.name,
        )


class PostgresStore:
    def __init__(
        self,
        pool: asyncpg.Pool[asyncpg.Record],
        max_leased_per_tenant: int | None,
        metrics: Metrics,
    ) -> None:
        self._pool = pool
        self._max_leased_per_tenant = max_leased_per_tenant
        self._metrics = metrics

    @classmethod
    async def open(
        cls,
        dsn: str,
        *,
        pool_size: int = 10,
        max_leased_per_tenant: int | None = None,
        metrics: Metrics | None = None,
    ) -> PostgresStore:
        """Connect. `pool_size` caps this process's connections; keep the sum over all
        processes under the server's `max_connections`. `max_leased_per_tenant` is how many
        sessions of one tenant `claim` lets workers hold at once; None is any number."""
        return cls(
            await open_pool(
                dsn, size=pool_size, command_timeout_s=_COMMAND_TIMEOUT_S, init=_init_connection
            ),
            max_leased_per_tenant,
            metrics or Metrics(),
        )

    async def close(self) -> None:
        await close_pool(self._pool)

    @contextlib.asynccontextmanager
    async def _connection(self) -> AsyncIterator[PoolConnectionProxy[asyncpg.Record]]:
        """A connection from the pool, given back afterwards. When none comes free within the
        deadline, more is waiting for the database than this process gets through: that is
        said as `Overloaded`, so that callers can tell it from a fault of their operation."""
        try:
            conn = await self._pool.acquire(timeout=ACQUIRE_TIMEOUT_S)
        except TimeoutError:
            self._metrics.store_overloaded.inc()
            raise Overloaded(_OVERLOADED_RETRY_S) from None
        try:
            yield conn
        finally:
            await self._pool.release(conn)

    async def _fetch(self, query: str, *args: object) -> list[asyncpg.Record]:
        async with self._connection() as conn:
            return await conn.fetch(query, *args)

    async def _fetchrow(self, query: str, *args: object) -> asyncpg.Record | None:
        async with self._connection() as conn:
            return await conn.fetchrow(query, *args)

    async def migrate(self) -> None:
        async with self._connection() as conn, conn.transaction():
            await migrate_schema(conn)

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

    async def get_tenant_by_name(self, name: str) -> Tenant | None:
        row = await self._fetchrow(
            "SELECT * FROM tenants WHERE name = $1 ORDER BY created_at, id LIMIT 1", name
        )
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
        if not await self._fetch("DELETE FROM api_keys WHERE id = $1 RETURNING id", key_id):
            raise NotFound(f"key {key_id}")

    async def list_api_keys(self, tenant_id: str) -> list[ApiKey]:
        rows = await self._fetch(
            "SELECT * FROM api_keys WHERE tenant_id = $1 ORDER BY created_at, id", tenant_id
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
        session_id = new_id("ses")
        created = SessionCreated(config=config, parent_id=parent_id, forked_at_seq=forked_at_seq)
        log = (created, *events)
        # A fork or an import brings a whole log, and writing it out as jsonb takes long.
        documents = await off_loop(
            len(log), lambda: [_jsonb(data.model_dump_json()) for data in log]
        )
        row = await self._fetchrow(
            "WITH created AS ("
            "INSERT INTO sessions (id, tenant_id, title, config, head_seq, parent_id,"
            " forked_at_seq) VALUES ($1, $2, $3, $4::jsonb, cardinality($7::text[]), $5, $6)"
            " RETURNING *"
            "), log AS ("
            "INSERT INTO events (session_id, seq, ts, data)"
            " SELECT created.id, n, created.created_at, document::jsonb"
            " FROM created, unnest($7::text[]) WITH ORDINALITY AS incoming (document, n)"
            ") SELECT *, FALSE AS leased FROM created",
            session_id,
            tenant_id,
            title,
            _jsonb(config.model_dump_json()),
            parent_id,
            forked_at_seq,
            documents,
        )
        assert row is not None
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

    async def count_sessions(self, tenant_id: str) -> int:
        # Answered from the index `sessions_by_tenant`.
        row = await self._fetchrow(
            "SELECT count(*) AS sessions FROM sessions WHERE tenant_id = $1", tenant_id
        )
        assert row is not None
        count: int = row["sessions"]
        return count

    async def list_family(
        self, tenant_id: str, session_id: str, *, limit: int
    ) -> list[FamilyMember]:
        rows = await self._fetch(_LIST_FAMILY, tenant_id, session_id, limit, FIRST_MESSAGE_CHARS)
        return [_member(row) for row in rows]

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
        row = await self._fetchrow(
            "SELECT * FROM append_events($1, $2::text[], $3, $4, $5, $6)",
            session_id,
            [document for _, document in storable],
            expected_seq,
            writer,
            wake,
            dedupe_key,
        )
        assert row is not None
        match row["outcome"]:
            case "not_found":
                raise NotFound(f"session {session_id}")
            case "lease_lost":
                raise LeaseLost(session_id)
            case "conflict":
                raise SeqConflict(row["head"])
            case "repeated":
                repeated = await self._fetch(
                    "SELECT seq, ts, data FROM events"
                    " WHERE session_id = $1 AND seq BETWEEN $2 AND $3 ORDER BY seq",
                    session_id,
                    row["seq_from"],
                    row["seq_to"],
                )
                return [_event(session_id, event) for event in repeated]
        return [
            Event(session_id=session_id, seq=seq, ts=row["stamped_at"], data=data)
            for seq, (data, _) in enumerate(storable, start=row["seq_from"])
        ]

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]:
        async with self._connection() as conn:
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
            "SELECT session_id, queued_at FROM claim_sessions($1, $2, $3, $4)",
            worker_id,
            lease_s,
            limit,
            self._max_leased_per_tenant,
        )
        return [
            row["session_id"]
            for row in sorted(rows, key=lambda r: (r["queued_at"], r["session_id"]))
        ]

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
        # The first condition repeats the one of the index `sessions_active` word for word,
        # which lets the planner use it; the second leaves out the leases that have run out.
        row = await self._fetchrow(
            "SELECT count(*) AS active FROM sessions WHERE tenant_id = $1"
            " AND (pending OR lease_owner IS NOT NULL)"
            " AND (pending OR lease_until > clock_timestamp())",
            tenant_id,
        )
        assert row is not None
        active: int = row["active"]
        return active

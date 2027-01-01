"""EventStore on PostgreSQL, for any number of api and worker processes on one database.

An operation is one statement and so one round trip, except `migrate`, `delete_tenant`,
`add_note`, `tenant_for_email`, an `append` that repeats a dedupe key, a `read` that finds
nothing, the first use of a key in a day and `read_live_sessions`, which counts and then lists.
`append` calls the SQL function `append_events` from the schema, which locks the session's row:
appends to one session queue behind each other and seqs stay gapless, while appends to different
sessions wait for each other only to count what their tenant used. `claim` calls
`claim_sessions`: claims of different workers run one after the other, which keeps the cap on a
tenant's leased sessions exact, and a claim skips a row an append has locked instead of waiting
for it. Every time, lease expiry included, is read from the database clock, so processes whose
clocks differ agree on who holds a lease.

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
from datetime import UTC, date, datetime, time, timedelta

import asyncpg
from asyncpg.pool import PoolConnectionProxy
from pydantic import JsonValue, TypeAdapter

from singletree.emails import compared
from singletree.events import Event, EventData, RunStatus, SessionConfig, SessionCreated
from singletree.ids import new_id
from singletree.metrics import Metrics
from singletree.offloop import off_loop
from singletree.pgpool import ACQUIRE_TIMEOUT_S, close_pool, open_pool
from singletree.protocols import (
    FIRST_MESSAGE_CHARS,
    ActiveTenants,
    AdminSession,
    ApiKey,
    BrowserSession,
    DayUsage,
    FamilyMember,
    LeaseLost,
    LiveSession,
    LiveSessions,
    Note,
    NoteAuthor,
    NotFound,
    Overloaded,
    PendingSignIn,
    RunOutcome,
    SeqConflict,
    SessionRecord,
    SessionStatus,
    Tenant,
    TenantCounts,
    TenantPage,
    TenantPlace,
    TenantSort,
    TenantStats,
    TenantUsage,
)
from singletree.store.keys import (
    ADMIN_CODE_PREFIX,
    ADMIN_SESSION_PREFIX,
    SIGNIN_SESSION_PREFIX,
    SIGNIN_STATE_PREFIX,
    hash_secret,
    new_secret,
    secret_prefix,
)
from singletree.store.migrations import FOLDED_TENANTS, load_migrations, outstanding
from singletree.store.usage import counts_of, first_of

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

_APPEND = "SELECT * FROM append_events($1, $2::text[], $3, $4, $5, $6)"
# The same, and what the events add to the tenant's usage of the day they are stored on: $7 and
# on are the fields of `usage.Counts` after `sessions`.
_APPEND_AND_COUNT = """
WITH appended AS MATERIALIZED (
    SELECT * FROM append_events($1, $2::text[], $3, $4, $5, $6)
), counted AS (
    INSERT INTO tenant_usage AS used (tenant_id, day, runs, completed, failed, cancelled,
        stalled, budget_exhausted, prompt_tokens, completion_tokens)
    SELECT sessions.tenant_id, (appended.stamped_at AT TIME ZONE 'UTC')::date,
        $7::bigint, $8::bigint, $9::bigint, $10::bigint, $11::bigint, $12::bigint,
        $13::bigint, $14::bigint
    FROM appended JOIN sessions ON sessions.id = $1
    WHERE appended.outcome = 'appended'
    ON CONFLICT (tenant_id, day) DO UPDATE SET
        runs = used.runs + excluded.runs,
        completed = used.completed + excluded.completed,
        failed = used.failed + excluded.failed,
        cancelled = used.cancelled + excluded.cancelled,
        stalled = used.stalled + excluded.stalled,
        budget_exhausted = used.budget_exhausted + excluded.budget_exhausted,
        prompt_tokens = used.prompt_tokens + excluded.prompt_tokens,
        completion_tokens = used.completion_tokens + excluded.completion_tokens
)
SELECT * FROM appended
"""
_READ_USAGE = """
SELECT COALESCE(sum(sessions), 0)::bigint AS sessions, COALESCE(sum(runs), 0)::bigint AS runs,
    COALESCE(sum(completed), 0)::bigint AS completed, COALESCE(sum(failed), 0)::bigint AS failed,
    COALESCE(sum(cancelled), 0)::bigint AS cancelled, COALESCE(sum(stalled), 0)::bigint AS stalled,
    COALESCE(sum(budget_exhausted), 0)::bigint AS budget_exhausted,
    COALESCE(sum(prompt_tokens), 0)::bigint AS prompt_tokens,
    COALESCE(sum(completion_tokens), 0)::bigint AS completion_tokens
FROM tenant_usage WHERE tenant_id = $1 AND day BETWEEN $2 AND $3
"""


# What the admin page reads. The usage of all tenants over a range of days is found by the
# index `tenant_usage_by_day`.
#
# One pass over `tenants`. $1, $2 and $3 are when today, the 7 days and the 30 days began.
_COUNT_TENANTS = """
SELECT count(*) AS total, count(email) AS with_email,
    count(*) FILTER (WHERE created_at >= $1) AS new_today,
    count(*) FILTER (WHERE created_at >= $2) AS new_7d,
    count(*) FILTER (WHERE created_at >= $3) AS new_30d
FROM tenants
"""
# The rows of usage of the last 30 days. $1 is today, $2 and $3 the first of the 7 and 30 days.
_COUNT_ACTIVE_TENANTS = """
SELECT count(*) FILTER (WHERE last_day = $1) AS today,
    count(*) FILTER (WHERE last_day >= $2) AS week,
    count(*) AS month
FROM (
    SELECT max(day) AS last_day FROM tenant_usage
    WHERE day BETWEEN $3 AND $1 AND (sessions > 0 OR runs > 0)
    GROUP BY tenant_id
) AS active
"""
# The sessions that are queued or running are those of the index `sessions_active`, less the
# ones whose lease has run out. `now()` is one moment for the whole statement.
_COUNT_LIVE = """
SELECT (SELECT count(*) FROM sessions) AS total,
    count(*) FILTER (WHERE lease_until IS NULL OR lease_until <= now()) AS queued,
    count(*) FILTER (WHERE lease_until > now()) AS running,
    count(DISTINCT tenant_id) AS tenants
FROM sessions
WHERE (pending OR lease_owner IS NOT NULL) AND (pending OR lease_until > now())
"""
_LIST_LIVE = """
SELECT s.id, s.tenant_id, t.name, s.updated_at,
    COALESCE(s.lease_until > now(), FALSE) AS leased
FROM sessions AS s JOIN tenants AS t ON t.id = s.tenant_id
WHERE (s.pending OR s.lease_owner IS NOT NULL) AND (s.pending OR s.lease_until > now())
ORDER BY s.updated_at, s.id LIMIT $1
"""
# The rows of usage of the days asked for: of all tenants, or of one by the primary key.
_DAYS = """
SELECT day, count(*) FILTER (WHERE sessions > 0 OR runs > 0) AS active_tenants,
    sum(sessions)::bigint AS sessions, sum(runs)::bigint AS runs,
    sum(completed)::bigint AS completed, sum(failed)::bigint AS failed,
    sum(cancelled)::bigint AS cancelled, sum(stalled)::bigint AS stalled,
    sum(budget_exhausted)::bigint AS budget_exhausted,
    sum(prompt_tokens)::bigint AS prompt_tokens,
    sum(completion_tokens)::bigint AS completion_tokens
FROM tenant_usage WHERE {of_one} AND day BETWEEN $1 AND $2
GROUP BY day
"""
_READ_DAYS = _DAYS.format(of_one="TRUE")
_READ_TENANT_DAYS = _DAYS.format(of_one="tenant_id = $3")
# One pass over `tenants`.
_COUNT_NEW_TENANTS = """
SELECT (created_at AT TIME ZONE 'UTC')::date AS day, count(*) AS tenants
FROM tenants WHERE created_at >= $1 AND created_at < $2
GROUP BY 1
"""
# Tenants with what each keeps and uses: the one asked for, or a page of them. Each number is a
# look by an index into the tenant's usage, sessions or keys. $1 is today, $2 the first of the
# 30 days, $3 the one tenant or the search, $4 how many, and $5 and $6 the place of the tenant
# that a page begins after.
_LAST_ACTIVE = """(SELECT day FROM tenant_usage AS used
        WHERE used.tenant_id = t.id AND (used.sessions > 0 OR used.runs > 0)
        ORDER BY day DESC LIMIT 1)"""
_RUNS = (
    "(SELECT COALESCE(sum(runs), 0)::bigint FROM tenant_usage"
    " WHERE tenant_id = t.id AND day BETWEEN $2 AND $1)"
)
_TOKENS = (
    "(SELECT COALESCE(sum(prompt_tokens + completion_tokens), 0)::bigint FROM tenant_usage"
    " WHERE tenant_id = t.id AND day BETWEEN $2 AND $1)"
)
_TENANT_STATS = """
SELECT t.id, t.name, t.email, t.created_at, {last_active} AS last_active_day,
    EXISTS (SELECT FROM sessions WHERE tenant_id = t.id
        AND (pending OR lease_owner IS NOT NULL) AND (pending OR lease_until > now()))
        AS active_now,
    (SELECT count(*) FROM sessions WHERE tenant_id = t.id) AS sessions,
    (SELECT count(*) FROM api_keys WHERE tenant_id = t.id) AS keys,
    {runs} AS runs_30d, {tokens} AS tokens_30d
FROM ({tenants}) AS t
ORDER BY {order}
"""
# A page: the tenants the search finds in the order of their places, from past the one at $5
# and $6. A search reads every tenant. Without one, a sort by name or time reads the page alone
# by its index, and the other sorts work out what they sort by for every tenant.
_PAGE = (
    "SELECT t.*, {place} AS place FROM tenants AS t WHERE {found}{past}"
    " ORDER BY place {direction}, t.id {direction} LIMIT $4"
)
_PAST = " AND ({place}, t.id) {beyond} ($5, $6)"
# What a page is sorted by, as `tenant_place` has it: text compares by code point, as COLLATE "C"
# does whatever the database's locale, and a day is ISO text, whatever DateStyle says, and the
# empty text for a tenant never active.
_LAST_ACTIVE_DAY = f"to_char({_LAST_ACTIVE}::timestamp, 'YYYY-MM-DD')"
_PLACES: dict[TenantSort, str] = {
    "name": "t.name_folded",
    "created": "t.created_at",
    "runs": _RUNS,
    "tokens": _TOKENS,
    "last_active": f"(COALESCE({_LAST_ACTIVE_DAY}, '') COLLATE \"C\")",
}
_FOUND = (
    "({search} = '' OR strpos(t.name_folded, {search}) > 0"
    " OR strpos(t.email_compared, {search}) > 0)"
)
_COUNT_FOUND = (
    "SELECT count(*) AS total, count(*) FILTER (WHERE {found}) AS matching"
    " FROM tenants AS t"
)
_COUNT_FOUND_TENANTS = _COUNT_FOUND.format(found=_FOUND.format(search="$1"))


def _tenant_stats_of(tenants: str, order: str) -> str:
    return _TENANT_STATS.format(
        last_active=_LAST_ACTIVE, runs=_RUNS, tokens=_TOKENS, tenants=tenants, order=order
    )


_READ_TENANT_STATS = _tenant_stats_of("SELECT * FROM tenants WHERE id = $3", "t.id")


def _page_of_tenant_stats(sort: TenantSort, *, descending: bool, after: bool) -> str:
    place = _PLACES[sort]
    direction, beyond = ("DESC", "<") if descending else ("ASC", ">")
    past = _PAST.format(place=place, beyond=beyond) if after else ""
    found = _FOUND.format(search="$3")
    page = _PAGE.format(place=place, found=found, past=past, direction=direction)
    return _tenant_stats_of(page, f"t.place {direction}, t.id {direction}")


def _start_of(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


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
    return Tenant(id=row["id"], name=row["name"], created_at=row["created_at"], email=row["email"])


def _browser_session(row: asyncpg.Record) -> BrowserSession:
    return BrowserSession(
        tenant_id=row["tenant_id"],
        email=row["email"],
        name=row["name"],
        verified=row["verified"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


def _admin_session(row: asyncpg.Record) -> AdminSession:
    return AdminSession(
        email=row["email"], created_at=row["created_at"], expires_at=row["expires_at"]
    )


def _tenant_stats(row: asyncpg.Record) -> TenantStats:
    return TenantStats(
        tenant=_tenant(row),
        last_active_day=row["last_active_day"],
        active_now=row["active_now"],
        sessions=row["sessions"],
        keys=row["keys"],
        runs_30d=row["runs_30d"],
        tokens_30d=row["tokens_30d"],
    )


def _api_key(row: asyncpg.Record) -> ApiKey:
    return ApiKey(
        id=row["id"],
        tenant_id=row["tenant_id"],
        label=row["label"],
        prefix=row["prefix"],
        created_at=row["created_at"],
        last_used_on=row["last_used_on"],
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


def _note(row: asyncpg.Record) -> Note:
    return Note(
        id=row["id"],
        tenant_id=row["tenant_id"],
        text=row["text"],
        created_at=row["created_at"],
        written_by=row["written_by"],
        session_id=row["session_id"],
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
        if migration.name == FOLDED_TENANTS:
            await _fold_tenants(conn)
        await conn.execute(
            "INSERT INTO schema_migrations (version, name) VALUES ($1, $2)",
            migration.version,
            migration.name,
        )


async def _fold_tenants(
    conn: asyncpg.Connection[asyncpg.Record] | PoolConnectionProxy[asyncpg.Record],
) -> None:
    """Fill the columns `FOLDED_TENANTS` adds for the tenants made before it."""
    rows = await conn.fetch("SELECT id, name, email FROM tenants")
    await conn.executemany(
        "UPDATE tenants SET name_folded = $2, email_compared = $3 WHERE id = $1",
        [(row["id"], row["name"].casefold(), _compared(row["email"])) for row in rows],
    )


def _compared(email: str | None) -> str | None:
    return None if email is None else compared(email)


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

    async def create_tenant(self, name: str, *, email: str | None = None) -> Tenant:
        row = await self._fetchrow(
            "INSERT INTO tenants (id, name, email, name_folded, email_compared)"
            " VALUES ($1, $2, $3, $4, $5) RETURNING *",
            new_id("ten"),
            name,
            email,
            name.casefold(),
            _compared(email),
        )
        assert row is not None
        return _tenant(row)

    async def set_tenant_email(self, tenant_id: str, email: str | None) -> None:
        row = await self._fetchrow(
            "UPDATE tenants SET email = $2, email_compared = $3 WHERE id = $1 RETURNING id",
            tenant_id,
            email,
            _compared(email),
        )
        if row is None:
            raise NotFound(f"tenant {tenant_id}")

    async def get_tenant(self, tenant_id: str) -> Tenant | None:
        row = await self._fetchrow("SELECT * FROM tenants WHERE id = $1", tenant_id)
        return None if row is None else _tenant(row)

    async def get_tenant_by_name(self, name: str) -> Tenant | None:
        row = await self._fetchrow(
            "SELECT * FROM tenants WHERE name = $1 ORDER BY created_at, id LIMIT 1", name
        )
        return None if row is None else _tenant(row)

    async def list_tenants(self) -> list[Tenant]:
        rows = await self._fetch("SELECT * FROM tenants ORDER BY created_at, id")
        return [_tenant(row) for row in rows]

    async def delete_tenant(self, tenant_id: str) -> bool:
        async with self._connection() as conn, conn.transaction():
            # `create_session` holds a share of this lock until it commits. So the statement
            # after this one sees every session made so far, and none is made meanwhile.
            if not await conn.fetch("SELECT id FROM tenants WHERE id = $1 FOR UPDATE", tenant_id):
                raise NotFound(f"tenant {tenant_id}")
            if await conn.fetchval(
                "SELECT EXISTS (SELECT 1 FROM sessions WHERE tenant_id = $1)", tenant_id
            ):
                return False
            await conn.execute("DELETE FROM tenant_usage WHERE tenant_id = $1", tenant_id)
            # Its keys and notes go with the tenant: they refer to it with ON DELETE CASCADE.
            await conn.execute("DELETE FROM tenants WHERE id = $1", tenant_id)
            return True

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

    async def get_api_key(self, key_id: str) -> ApiKey | None:
        row = await self._fetchrow("SELECT * FROM api_keys WHERE id = $1", key_id)
        return None if row is None else _api_key(row)

    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        row = await self._fetchrow(
            "SELECT *, (clock_timestamp() AT TIME ZONE 'UTC')::date AS today"
            " FROM api_keys WHERE secret_hash = $1",
            hash_secret(secret),
        )
        if row is not None and row["last_used_on"] != row["today"]:
            row = await self._fetchrow(
                "UPDATE api_keys SET last_used_on = $2 WHERE id = $1 RETURNING *",
                row["id"],
                row["today"],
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

    # ---- notes

    async def add_note(
        self,
        tenant_id: str,
        text: str,
        *,
        written_by: NoteAuthor,
        session_id: str | None = None,
        limit: int,
    ) -> tuple[Note, bool] | None:
        async with self._connection() as conn, conn.transaction():
            # One writer of a tenant's notes at a time, so that the limit and "the same text"
            # hold. NO KEY: its sessions are still made meanwhile.
            tenant = "SELECT id FROM tenants WHERE id = $1 FOR NO KEY UPDATE"
            if not await conn.fetch(tenant, tenant_id):
                raise NotFound(f"tenant {tenant_id}")
            same = await conn.fetchrow(
                "SELECT * FROM notes WHERE tenant_id = $1 AND text = $2", tenant_id, text
            )
            if same is not None:
                return _note(same), False
            count = "SELECT count(*) FROM notes WHERE tenant_id = $1"
            if await conn.fetchval(count, tenant_id) >= limit:
                return None
            row = await conn.fetchrow(
                "INSERT INTO notes (id, tenant_id, text, written_by, session_id)"
                " VALUES ($1, $2, $3, $4, $5) RETURNING *",
                new_id("note"),
                tenant_id,
                text,
                written_by,
                session_id,
            )
        assert row is not None
        return _note(row), True

    async def list_notes(
        self, tenant_id: str, *, limit: int | None = None, before: str | None = None
    ) -> list[Note]:
        rows = await self._fetch(
            "SELECT * FROM notes WHERE tenant_id = $1 AND ($2::text IS NULL OR id < $2)"
            " ORDER BY id DESC LIMIT $3",
            tenant_id,
            before,
            limit,
        )
        return [_note(row) for row in rows]

    async def delete_note(self, tenant_id: str, note_id: str) -> bool:
        return bool(
            await self._fetch(
                "DELETE FROM notes WHERE tenant_id = $1 AND id = $2 RETURNING id",
                tenant_id,
                note_id,
            )
        )

    async def delete_notes(self, tenant_id: str) -> None:
        await self._fetch("DELETE FROM notes WHERE tenant_id = $1", tenant_id)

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
            "WITH tenant AS (SELECT id FROM tenants WHERE id = $2 FOR KEY SHARE"
            "), created AS ("
            "INSERT INTO sessions (id, tenant_id, title, config, head_seq, parent_id,"
            " forked_at_seq) SELECT $1::text, tenant.id, $3::text, $4::jsonb,"
            " cardinality($7::text[]), $5::text, $6::integer FROM tenant RETURNING *"
            "), log AS ("
            "INSERT INTO events (session_id, seq, ts, data)"
            " SELECT created.id, n, created.created_at, document::jsonb"
            " FROM created, unnest($7::text[]) WITH ORDINALITY AS incoming (document, n)"
            "), counted AS ("
            "INSERT INTO tenant_usage AS used (tenant_id, day, sessions)"
            " SELECT tenant_id, (created_at AT TIME ZONE 'UTC')::date, 1 FROM created"
            " ON CONFLICT (tenant_id, day) DO UPDATE SET sessions = used.sessions + 1"
            ") SELECT *, FALSE AS leased FROM created",
            session_id,
            tenant_id,
            title,
            _jsonb(config.model_dump_json()),
            parent_id,
            forked_at_seq,
            documents,
        )
        if row is None:
            raise NotFound(f"tenant {tenant_id}")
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

    async def list_idle_sessions(self, before: datetime, *, limit: int) -> list[str]:
        # No index: this is asked once an hour, and an index on `updated_at` would have to be
        # written with every append.
        rows = await self._fetch(
            "SELECT id FROM sessions WHERE updated_at < $1 AND NOT pending"
            " AND (lease_until IS NULL OR lease_until <= clock_timestamp())"
            " ORDER BY updated_at LIMIT $2",
            before,
            limit,
        )
        return [row["id"] for row in rows]

    async def delete_session(self, session_id: str, *, idle_since: datetime | None = None) -> bool:
        # A DELETE that has to wait for an append looks at its conditions again afterwards.
        gone = await self._fetch(
            "WITH gone AS (DELETE FROM sessions WHERE id = $1 AND ($2::timestamptz IS NULL"
            " OR (updated_at < $2 AND NOT pending"
            " AND (lease_until IS NULL OR lease_until <= clock_timestamp())))"
            " RETURNING id, tenant_id)"
            " INSERT INTO deleted_sessions (session_id, tenant_id) SELECT id, tenant_id FROM gone"
            " RETURNING session_id",
            session_id,
            idle_since,
        )
        return bool(gone)

    async def list_deleted_sessions(self, tenant_id: str | None = None) -> list[str]:
        rows = await self._fetch(
            "SELECT session_id FROM deleted_sessions WHERE $1::text IS NULL OR tenant_id = $1"
            " ORDER BY deleted_at",
            tenant_id,
        )
        return [row["session_id"] for row in rows]

    async def forget_session(self, session_id: str) -> None:
        await self._fetch("DELETE FROM deleted_sessions WHERE session_id = $1", session_id)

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
        counts = counts_of(events)
        row = await self._fetchrow(
            _APPEND if counts is None else _APPEND_AND_COUNT,
            session_id,
            [document for _, document in storable],
            expected_seq,
            writer,
            wake,
            dedupe_key,
            *(counts or ())[1:],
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

    async def read_usage(self, tenant_id: str, *, since: date, until: date) -> TenantUsage:
        row = await self._fetchrow(_READ_USAGE, tenant_id, since, until)
        assert row is not None
        return TenantUsage(**dict(row.items()))

    # ---- the admin page

    async def count_tenants(self, today: date) -> TenantCounts:
        row = await self._fetchrow(
            _COUNT_TENANTS,
            _start_of(today),
            _start_of(first_of(today, 7)),
            _start_of(first_of(today, 30)),
        )
        assert row is not None
        return TenantCounts(**dict(row.items()))

    async def count_active_tenants(self, today: date) -> ActiveTenants:
        row = await self._fetchrow(
            _COUNT_ACTIVE_TENANTS, today, first_of(today, 7), first_of(today, 30)
        )
        assert row is not None
        return ActiveTenants(**dict(row.items()))

    async def read_live_sessions(self, *, limit: int) -> LiveSessions:
        async with self._connection() as conn:
            counts = await conn.fetchrow(_COUNT_LIVE)
            rows = await conn.fetch(_LIST_LIVE, max(limit, 0))
        assert counts is not None
        oldest = tuple(
            LiveSession(
                session_id=row["id"],
                tenant_id=row["tenant_id"],
                tenant_name=row["name"],
                status="running" if row["leased"] else "queued",
                since=row["updated_at"],
            )
            for row in rows
        )
        return LiveSessions(**dict(counts.items()), oldest=oldest)

    async def read_days(
        self, *, since: date, until: date, tenant_id: str | None = None
    ) -> dict[date, DayUsage]:
        if tenant_id is None:
            rows = await self._fetch(_READ_DAYS, since, until)
        else:
            rows = await self._fetch(_READ_TENANT_DAYS, since, until, tenant_id)
        days = [dict(row.items()) for row in rows]
        return {used.pop("day"): DayUsage(**used) for used in days}

    async def count_new_tenants(self, *, since: date, until: date) -> dict[date, int]:
        rows = await self._fetch(
            _COUNT_NEW_TENANTS, _start_of(since), _start_of(until + timedelta(days=1))
        )
        return {row["day"]: row["tenants"] for row in rows}

    async def read_tenant_stats(self, *, today: date, tenant_id: str) -> TenantStats | None:
        row = await self._fetchrow(_READ_TENANT_STATS, today, first_of(today, 30), tenant_id)
        return None if row is None else _tenant_stats(row)

    async def page_tenant_stats(
        self,
        *,
        today: date,
        search: str,
        sort: TenantSort,
        descending: bool,
        after: TenantPlace | None,
        limit: int,
    ) -> TenantPage:
        page = _page_of_tenant_stats(sort, descending=descending, after=after is not None)
        async with self._connection() as conn:
            counts = await conn.fetchrow(_COUNT_FOUND_TENANTS, search)
            rows = await conn.fetch(page, today, first_of(today, 30), search, limit, *after or ())
        assert counts is not None
        return TenantPage(**dict(counts.items()), stats=tuple(_tenant_stats(row) for row in rows))

    # ---- signing in to the admin page

    async def create_admin_code(self, email: str, *, ttl_s: float) -> tuple[str, datetime]:
        code = new_secret(ADMIN_CODE_PREFIX)
        row = await self._fetchrow(
            "WITH expired AS (DELETE FROM admin_codes WHERE expires_at <= clock_timestamp()) "
            "INSERT INTO admin_codes (code_hash, email, expires_at)"
            " VALUES ($1, $2, clock_timestamp() + make_interval(secs => $3))"
            " RETURNING expires_at",
            hash_secret(code),
            email,
            ttl_s,
        )
        assert row is not None
        return code, row["expires_at"]

    async def redeem_admin_code(
        self, code: str, *, emails: Sequence[str], session_s: float
    ) -> tuple[AdminSession, str] | None:
        # `used` decides who gets the session: it takes the code as it reads it, and a second
        # caller waits for the row and then finds it gone.
        token = new_secret(ADMIN_SESSION_PREFIX)
        row = await self._fetchrow(
            "WITH expired AS (DELETE FROM admin_sessions WHERE expires_at <= clock_timestamp()"
            "), used AS ("
            "DELETE FROM admin_codes WHERE code_hash = $1 AND expires_at > clock_timestamp()"
            " AND email = ANY($2::text[]) RETURNING email"
            ") INSERT INTO admin_sessions (token_hash, email, created_at, expires_at)"
            " SELECT $3::text, email, now(), now() + make_interval(secs => $4) FROM used"
            " RETURNING email, created_at, expires_at",
            hash_secret(code),
            list(emails),
            hash_secret(token),
            session_s,
        )
        return None if row is None else (_admin_session(row), token)

    async def get_admin_session(self, token: str) -> AdminSession | None:
        row = await self._fetchrow(
            "SELECT * FROM admin_sessions WHERE token_hash = $1 AND expires_at > clock_timestamp()",
            hash_secret(token),
        )
        return None if row is None else _admin_session(row)

    async def delete_admin_session(self, token: str) -> None:
        await self._fetch("DELETE FROM admin_sessions WHERE token_hash = $1", hash_secret(token))

    async def list_admin_sessions(self) -> list[AdminSession]:
        rows = await self._fetch(
            "SELECT * FROM admin_sessions WHERE expires_at > clock_timestamp()"
            " ORDER BY created_at, email"
        )
        return [_admin_session(row) for row in rows]

    async def delete_admin_signins(self, email: str) -> tuple[int, int]:
        row = await self._fetchrow(
            "WITH sessions AS ("
            "DELETE FROM admin_sessions WHERE email = $1 RETURNING expires_at"
            "), codes AS ("
            "DELETE FROM admin_codes WHERE email = $1 RETURNING expires_at"
            ") SELECT"
            " (SELECT count(*) FROM sessions WHERE expires_at > clock_timestamp()) AS sessions,"
            " (SELECT count(*) FROM codes WHERE expires_at > clock_timestamp()) AS codes",
            email,
        )
        assert row is not None
        return row["sessions"], row["codes"]

    async def keep_admin_signins(self, emails: Sequence[str]) -> None:
        await self._fetch(
            "WITH codes AS (DELETE FROM admin_codes WHERE email <> ALL($1::text[]))"
            " DELETE FROM admin_sessions WHERE email <> ALL($1::text[])",
            list(emails),
        )

    # ---- signing in through an identity provider

    async def tenant_for_email(self, email: str, *, name: str) -> Tenant:
        async with self._connection() as conn, conn.transaction():
            # Callers that look for one address wait for one another, so only one makes it.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))", f"tenant of {email}"
            )
            # By the form Python made when the address was stored, as in the other stores.
            found = await conn.fetchrow(
                "SELECT * FROM tenants WHERE email_compared = $1 ORDER BY created_at, id LIMIT 1",
                email,
            )
            if found is not None:
                return _tenant(found)
            made = await conn.fetchrow(
                "INSERT INTO tenants (id, name, email, name_folded, email_compared)"
                " VALUES ($1, $2, $3, $4, $5) RETURNING *",
                new_id("ten"),
                name,
                email,
                name.casefold(),
                compared(email),
            )
            assert made is not None
            return _tenant(made)

    async def create_pending_sign_in(
        self, pending: PendingSignIn, *, browser: str, ttl_s: float
    ) -> str:
        state = new_secret(SIGNIN_STATE_PREFIX)
        await self._fetch(
            "WITH expired AS (DELETE FROM signin_states WHERE expires_at <= clock_timestamp())"
            " INSERT INTO signin_states"
            " (state_hash, browser_hash, nonce, verifier, return_to, expires_at)"
            " VALUES ($1, $2, $3, $4, $5, clock_timestamp() + make_interval(secs => $6))",
            hash_secret(state),
            hash_secret(browser),
            pending.nonce,
            pending.verifier,
            pending.return_to,
            ttl_s,
        )
        return state

    async def redeem_pending_sign_in(self, state: str, *, browser: str) -> PendingSignIn | None:
        row = await self._fetchrow(
            "DELETE FROM signin_states WHERE state_hash = $1 AND browser_hash = $2"
            " AND expires_at > clock_timestamp() RETURNING nonce, verifier, return_to",
            hash_secret(state),
            hash_secret(browser),
        )
        if row is None:
            return None
        return PendingSignIn(
            nonce=row["nonce"], verifier=row["verifier"], return_to=row["return_to"]
        )

    async def create_browser_session(
        self, tenant_id: str, *, email: str, name: str, verified: bool, session_s: float
    ) -> tuple[BrowserSession, str]:
        token = new_secret(SIGNIN_SESSION_PREFIX)
        try:
            row = await self._fetchrow(
                "WITH expired AS"
                " (DELETE FROM browser_sessions WHERE expires_at <= clock_timestamp())"
                " INSERT INTO browser_sessions"
                " (token_hash, tenant_id, email, name, verified, created_at, expires_at)"
                " VALUES ($1, $2, $3, $4, $5, now(), now() + make_interval(secs => $6))"
                " RETURNING *",
                hash_secret(token),
                tenant_id,
                email,
                name,
                verified,
                session_s,
            )
        except asyncpg.ForeignKeyViolationError:
            raise NotFound(f"tenant {tenant_id}") from None
        assert row is not None
        return _browser_session(row), token

    async def get_browser_session(self, token: str) -> BrowserSession | None:
        row = await self._fetchrow(
            "SELECT * FROM browser_sessions"
            " WHERE token_hash = $1 AND expires_at > clock_timestamp()",
            hash_secret(token),
        )
        return None if row is None else _browser_session(row)

    async def delete_browser_session(self, token: str) -> None:
        await self._fetch("DELETE FROM browser_sessions WHERE token_hash = $1", hash_secret(token))

    async def list_browser_sessions(self) -> list[BrowserSession]:
        rows = await self._fetch(
            "SELECT * FROM browser_sessions WHERE expires_at > clock_timestamp()"
            " ORDER BY created_at, email"
        )
        return [_browser_session(row) for row in rows]

    async def delete_browser_sessions(
        self, *, email: str | None = None, tenant_id: str | None = None
    ) -> int:
        row = await self._fetchrow(
            "WITH ended AS ("
            "DELETE FROM browser_sessions WHERE email = $1 OR tenant_id = $2 RETURNING expires_at"
            ") SELECT count(*) FILTER (WHERE expires_at > clock_timestamp()) AS live FROM ended",
            email,
            tenant_id,
        )
        assert row is not None
        live: int = row["live"]
        return live

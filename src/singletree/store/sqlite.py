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

from singletree.emails import compared
from singletree.events import Event, EventData, SessionConfig, SessionCreated
from singletree.ids import new_id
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
from singletree.store.usage import Counts, counts_of, first_of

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
# What the admin page reads. The usage of all tenants over a range of days is found by the
# index `tenant_usage_by_day`, which SQLite is told to use: for a GROUP BY on the tenant it
# would rather read the whole table in the order of its primary key.
#
# One pass over `tenants`.
COUNT_TENANTS = """
SELECT count(*) AS total, count(email) AS with_email,
    count(*) FILTER (WHERE created_at >= :today) AS new_today,
    count(*) FILTER (WHERE created_at >= :week) AS new_7d,
    count(*) FILTER (WHERE created_at >= :month) AS new_30d
FROM tenants
"""
# The rows of usage of the last 30 days.
COUNT_ACTIVE_TENANTS = """
SELECT count(*) FILTER (WHERE last_day = :today) AS today,
    count(*) FILTER (WHERE last_day >= :week) AS week,
    count(*) AS month
FROM (
    SELECT max(day) AS last_day FROM tenant_usage INDEXED BY tenant_usage_by_day
    WHERE day BETWEEN :month AND :today AND (sessions > 0 OR runs > 0)
    GROUP BY tenant_id
)
"""
# The sessions that are queued or running are those of the index `sessions_active`, less the
# ones whose lease has run out. All sessions are counted from the smallest index there is.
COUNT_LIVE = """
SELECT (SELECT count(*) FROM sessions) AS total,
    count(*) FILTER (WHERE lease_until IS NULL OR lease_until <= :now) AS queued,
    count(*) FILTER (WHERE lease_until > :now) AS running,
    count(DISTINCT tenant_id) AS tenants
FROM sessions
WHERE (pending = 1 OR lease_owner IS NOT NULL) AND (pending = 1 OR lease_until > :now)
"""
LIST_LIVE = """
SELECT s.id, s.tenant_id, t.name, s.updated_at, coalesce(s.lease_until > :now, 0) AS leased
FROM sessions AS s CROSS JOIN tenants AS t ON t.id = s.tenant_id
WHERE (s.pending = 1 OR s.lease_owner IS NOT NULL) AND (s.pending = 1 OR s.lease_until > :now)
ORDER BY s.updated_at, s.id LIMIT :limit
"""
# The rows of usage of the days asked for: of all tenants, or of one by the primary key.
_DAYS = """
SELECT day, count(*) FILTER (WHERE sessions > 0 OR runs > 0) AS active_tenants,
    sum(sessions) AS sessions, sum(runs) AS runs, sum(completed) AS completed,
    sum(failed) AS failed, sum(cancelled) AS cancelled, sum(stalled) AS stalled,
    sum(budget_exhausted) AS budget_exhausted, sum(prompt_tokens) AS prompt_tokens,
    sum(completion_tokens) AS completion_tokens
FROM tenant_usage {by_day} WHERE {of_one} AND day BETWEEN :since AND :until
GROUP BY day
"""
READ_DAYS = _DAYS.format(by_day="INDEXED BY tenant_usage_by_day", of_one="TRUE")
READ_TENANT_DAYS = _DAYS.format(by_day="", of_one="tenant_id = :tenant")
# One pass over `tenants`.
COUNT_NEW_TENANTS = """
SELECT date(created_at / 1000000, 'unixepoch') AS day, count(*) AS tenants
FROM tenants WHERE created_at >= :since AND created_at < :after
GROUP BY day
"""
# Tenants with what each keeps and uses: the one asked for, or a page of them. Each number is a
# look by an index into the tenant's usage, sessions or keys.
_LAST_ACTIVE = (
    "(SELECT max(day) FROM tenant_usage WHERE tenant_id = t.id AND (sessions > 0 OR runs > 0))"
)
_RUNS = (
    "(SELECT coalesce(sum(runs), 0) FROM tenant_usage"
    " WHERE tenant_id = t.id AND day BETWEEN :month AND :today)"
)
_TOKENS = (
    "(SELECT coalesce(sum(prompt_tokens + completion_tokens), 0) FROM tenant_usage"
    " WHERE tenant_id = t.id AND day BETWEEN :month AND :today)"
)
_TENANT_STATS = """
SELECT t.id, t.name, t.email, t.created_at, {last_active} AS last_active_day,
    EXISTS (SELECT 1 FROM sessions WHERE tenant_id = t.id
        AND (pending = 1 OR lease_owner IS NOT NULL) AND (pending = 1 OR lease_until > :now))
        AS active_now,
    (SELECT count(*) FROM sessions WHERE tenant_id = t.id) AS sessions,
    (SELECT count(*) FROM api_keys WHERE tenant_id = t.id) AS keys,
    {runs} AS runs_30d, {tokens} AS tokens_30d
FROM ({tenants}) AS t
ORDER BY {order}
"""
# A page: the tenants the search finds in the order of their places, from past the one at :place
# and :id. A search reads every tenant. Without one, a sort by name or time reads the page alone
# by its index, and the other sorts work out what they sort by for every tenant.
_PAGE = (
    "SELECT t.*, {place} AS place FROM tenants AS t WHERE {found}{past}"
    " ORDER BY place {direction}, t.id {direction} LIMIT :limit"
)
_PAST = " AND ({place}, t.id) {beyond} (:place, :id)"
# What a page is sorted by, as `tenant_place` has it: text compares by code point, as BINARY
# does, and a day is ISO text here, so a tenant never active gets the empty text.
_PLACES: dict[TenantSort, str] = {
    "name": "t.name_folded",
    "created": "t.created_at",
    "runs": _RUNS,
    "tokens": _TOKENS,
    "last_active": f"coalesce({_LAST_ACTIVE}, '')",
}
_FOUND = (
    "(:search = '' OR instr(t.name_folded, :search) > 0"
    " OR instr(t.email_compared, :search) > 0)"
)
_COUNT_FOUND = (
    "SELECT count(*) AS total, count(*) FILTER (WHERE {found}) AS matching"
    " FROM tenants AS t"
)
COUNT_FOUND_TENANTS = _COUNT_FOUND.format(found=_FOUND)
# The oldest tenant with an address, by the form Python made when it was stored: SQLite's idea
# of case is that of ASCII only.
TENANT_BY_EMAIL = (
    "SELECT * FROM tenants WHERE email_compared = :email ORDER BY created_at, id LIMIT 1"
)


def _tenant_stats_of(tenants: str, order: str) -> str:
    return _TENANT_STATS.format(
        last_active=_LAST_ACTIVE, runs=_RUNS, tokens=_TOKENS, tenants=tenants, order=order
    )


READ_TENANT_STATS = _tenant_stats_of("SELECT * FROM tenants WHERE id = :tenant", "t.id")


def page_of_tenant_stats(sort: TenantSort, *, descending: bool, after: bool) -> str:
    place = _PLACES[sort]
    direction, beyond = ("DESC", "<") if descending else ("ASC", ">")
    past = _PAST.format(place=place, beyond=beyond) if after else ""
    page = _PAGE.format(place=place, found=_FOUND, past=past, direction=direction)
    return _tenant_stats_of(page, f"t.place {direction}, t.id {direction}")


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)
_EVENT_DATA: TypeAdapter[EventData] = TypeAdapter(EventData)


def _micros(moment: datetime) -> int:
    return (moment - _EPOCH) // _MICROSECOND


def _moment(micros: int) -> datetime:
    return _EPOCH + micros * _MICROSECOND


def _start_of(day: date) -> int:
    return _micros(datetime(day.year, day.month, day.day, tzinfo=UTC))


def _statements(script: str) -> Iterator[str]:
    """Split a migration into statements, so they can run inside one transaction."""
    statement = ""
    for line in script.splitlines(keepends=True):
        statement += line
        if sqlite3.complete_statement(statement):
            yield statement
            statement = ""


def _fold_tenants(db: sqlite3.Connection) -> None:
    """Fill the columns `FOLDED_TENANTS` adds for the tenants made before it."""
    rows = db.execute("SELECT id, name, email FROM tenants").fetchall()
    db.executemany(
        "UPDATE tenants SET name_folded = ?, email_compared = ? WHERE id = ?",
        [(row["name"].casefold(), _compared(row["email"]), row["id"]) for row in rows],
    )


def _compared(email: str | None) -> str | None:
    return None if email is None else compared(email)


def _bound(value: str | datetime | int) -> str | int:
    """A value of `tenant_place` as it is stored."""
    return _micros(value) if isinstance(value, datetime) else value


def _tenant(row: sqlite3.Row) -> Tenant:
    return Tenant(
        id=row["id"], name=row["name"], created_at=_moment(row["created_at"]), email=row["email"]
    )


def _admin_session(row: sqlite3.Row) -> AdminSession:
    return AdminSession(
        email=row["email"],
        created_at=_moment(row["created_at"]),
        expires_at=_moment(row["expires_at"]),
    )


def _browser_session(row: sqlite3.Row) -> BrowserSession:
    return BrowserSession(
        tenant_id=row["tenant_id"],
        email=row["email"],
        name=row["name"],
        verified=bool(row["verified"]),
        created_at=_moment(row["created_at"]),
        expires_at=_moment(row["expires_at"]),
    )


def _tenant_stats(row: sqlite3.Row) -> TenantStats:
    return TenantStats(
        tenant=_tenant(row),
        last_active_day=row["last_active_day"],
        active_now=row["active_now"],
        sessions=row["sessions"],
        keys=row["keys"],
        runs_30d=row["runs_30d"],
        tokens_30d=row["tokens_30d"],
    )


def _api_key(row: sqlite3.Row) -> ApiKey:
    return ApiKey(
        id=row["id"],
        tenant_id=row["tenant_id"],
        label=row["label"],
        prefix=row["prefix"],
        created_at=_moment(row["created_at"]),
        last_used_on=row["last_used_on"],
    )


def _note(row: sqlite3.Row) -> Note:
    return Note(
        id=row["id"],
        tenant_id=row["tenant_id"],
        text=row["text"],
        created_at=_moment(row["created_at"]),
        written_by=row["written_by"],
        session_id=row["session_id"],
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
                if migration.name == FOLDED_TENANTS:
                    _fold_tenants(db)
                db.execute(
                    "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
                    (migration.version, migration.name, applied_at),
                )

        await self._transact(migrate)

    # ---- tenants and keys

    async def create_tenant(self, name: str, *, email: str | None = None) -> Tenant:
        tenant = Tenant(id=new_id("ten"), name=name, created_at=self._now(), email=email)
        await self._write(
            "INSERT INTO tenants (id, name, created_at, email, name_folded, email_compared)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            tenant.id,
            tenant.name,
            _micros(tenant.created_at),
            tenant.email,
            name.casefold(),
            _compared(email),
        )
        return tenant

    async def set_tenant_email(self, tenant_id: str, email: str | None) -> None:
        rows = await self._write(
            "UPDATE tenants SET email = ?, email_compared = ? WHERE id = ? RETURNING id",
            email,
            _compared(email),
            tenant_id,
        )
        if not rows:
            raise NotFound(f"tenant {tenant_id}")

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
            # Its keys and notes go with the tenant: they refer to it with ON DELETE CASCADE.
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
        note = Note(
            id=new_id("note"),
            tenant_id=tenant_id,
            text=text,
            created_at=self._now(),
            written_by=written_by,
            session_id=session_id,
        )

        def add(db: sqlite3.Connection) -> tuple[Note, bool] | None:
            _require_tenant(db, tenant_id)
            same = db.execute(
                "SELECT * FROM notes WHERE tenant_id = ? AND text = ?", (tenant_id, text)
            ).fetchone()
            if same is not None:
                return _note(same), False
            ((kept,),) = db.execute("SELECT count(*) FROM notes WHERE tenant_id = ?", (tenant_id,))
            if kept >= limit:
                return None
            db.execute(
                "INSERT INTO notes (id, tenant_id, text, written_by, session_id, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (note.id, tenant_id, text, written_by, session_id, _micros(note.created_at)),
            )
            return note, True

        return await self._transact(add)

    async def list_notes(
        self, tenant_id: str, *, limit: int | None = None, before: str | None = None
    ) -> list[Note]:
        rows = await self._read(
            "SELECT * FROM notes WHERE tenant_id = :tenant AND (:before IS NULL OR id < :before)"
            " ORDER BY id DESC LIMIT :limit",
            tenant=tenant_id,
            before=before,
            limit=-1 if limit is None else max(limit, 0),
        )
        return [_note(row) for row in rows]

    async def delete_note(self, tenant_id: str, note_id: str) -> bool:
        return bool(
            await self._write(
                "DELETE FROM notes WHERE tenant_id = ? AND id = ? RETURNING id", tenant_id, note_id
            )
        )

    async def delete_notes(self, tenant_id: str) -> None:
        await self._write("DELETE FROM notes WHERE tenant_id = ?", tenant_id)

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

    # ---- the admin page

    async def count_tenants(self, today: date) -> TenantCounts:
        rows = await self._read(
            COUNT_TENANTS,
            today=_start_of(today),
            week=_start_of(first_of(today, 7)),
            month=_start_of(first_of(today, 30)),
        )
        return TenantCounts(**dict(rows[0]))

    async def count_active_tenants(self, today: date) -> ActiveTenants:
        rows = await self._read(
            COUNT_ACTIVE_TENANTS,
            today=today.isoformat(),
            week=first_of(today, 7).isoformat(),
            month=first_of(today, 30).isoformat(),
        )
        return ActiveTenants(**dict(rows[0]))

    async def read_live_sessions(self, *, limit: int) -> LiveSessions:
        now = _micros(self._now())
        (counts,) = await self._read(COUNT_LIVE, now=now)
        rows = await self._read(LIST_LIVE, now=now, limit=max(limit, 0))
        oldest = tuple(
            LiveSession(
                session_id=row["id"],
                tenant_id=row["tenant_id"],
                tenant_name=row["name"],
                status="running" if row["leased"] else "queued",
                since=_moment(row["updated_at"]),
            )
            for row in rows
        )
        return LiveSessions(**dict(counts), oldest=oldest)

    async def read_days(
        self, *, since: date, until: date, tenant_id: str | None = None
    ) -> dict[date, DayUsage]:
        rows = await self._read(
            READ_DAYS if tenant_id is None else READ_TENANT_DAYS,
            tenant=tenant_id,
            since=since.isoformat(),
            until=until.isoformat(),
        )
        days = [dict(row) for row in rows]
        return {date.fromisoformat(used.pop("day")): DayUsage(**used) for used in days}

    async def count_new_tenants(self, *, since: date, until: date) -> dict[date, int]:
        rows = await self._read(
            COUNT_NEW_TENANTS, since=_start_of(since), after=_start_of(until + timedelta(days=1))
        )
        return {date.fromisoformat(row["day"]): row["tenants"] for row in rows}

    async def read_tenant_stats(self, *, today: date, tenant_id: str) -> TenantStats | None:
        rows = await self._read(
            READ_TENANT_STATS,
            tenant=tenant_id,
            today=today.isoformat(),
            month=first_of(today, 30).isoformat(),
            now=_micros(self._now()),
        )
        return _tenant_stats(rows[0]) if rows else None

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
        (counts,) = await self._read(COUNT_FOUND_TENANTS, search=search)
        place, tenant_id = after or ("", "")
        rows = await self._read(
            page_of_tenant_stats(sort, descending=descending, after=after is not None),
            search=search,
            place=_bound(place),
            id=tenant_id,
            limit=limit,
            today=today.isoformat(),
            month=first_of(today, 30).isoformat(),
            now=_micros(self._now()),
        )
        return TenantPage(**dict(counts), stats=tuple(_tenant_stats(row) for row in rows))

    # ---- signing in to the admin page

    async def create_admin_code(self, email: str, *, ttl_s: float) -> tuple[str, datetime]:
        code, now = new_secret(ADMIN_CODE_PREFIX), self._now()
        expires_at = now + timedelta(seconds=ttl_s)

        def create(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM admin_codes WHERE expires_at <= ?", (_micros(now),))
            db.execute(
                "INSERT INTO admin_codes (code_hash, email, expires_at) VALUES (?, ?, ?)",
                (hash_secret(code), email, _micros(expires_at)),
            )

        await self._transact(create)
        return code, expires_at

    async def redeem_admin_code(
        self, code: str, *, emails: Sequence[str], session_s: float
    ) -> tuple[AdminSession, str] | None:
        token, now = new_secret(ADMIN_SESSION_PREFIX), self._now()
        expires_at = now + timedelta(seconds=session_s)

        def redeem(db: sqlite3.Connection) -> AdminSession | None:
            # This one statement decides who gets the session: it takes the code as it reads it.
            used = db.execute(
                "DELETE FROM admin_codes WHERE code_hash = ? AND expires_at > ?"
                " AND email IN (SELECT value FROM json_each(?)) RETURNING email",
                (hash_secret(code), _micros(now), json.dumps(list(emails))),
            ).fetchall()
            if not used:
                return None
            session = AdminSession(email=used[0]["email"], created_at=now, expires_at=expires_at)
            db.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (_micros(now),))
            db.execute(
                "INSERT INTO admin_sessions (token_hash, email, created_at, expires_at)"
                " VALUES (?, ?, ?, ?)",
                (hash_secret(token), session.email, _micros(now), _micros(expires_at)),
            )
            return session

        session = await self._transact(redeem)
        return None if session is None else (session, token)

    async def get_admin_session(self, token: str) -> AdminSession | None:
        rows = await self._read(
            "SELECT * FROM admin_sessions WHERE token_hash = ? AND expires_at > ?",
            hash_secret(token),
            _micros(self._now()),
        )
        return _admin_session(rows[0]) if rows else None

    async def delete_admin_session(self, token: str) -> None:
        await self._write("DELETE FROM admin_sessions WHERE token_hash = ?", hash_secret(token))

    async def list_admin_sessions(self) -> list[AdminSession]:
        rows = await self._read(
            "SELECT * FROM admin_sessions WHERE expires_at > ? ORDER BY created_at, email",
            _micros(self._now()),
        )
        return [_admin_session(row) for row in rows]

    async def delete_admin_signins(self, email: str) -> tuple[int, int]:
        now = _micros(self._now())

        def delete(db: sqlite3.Connection) -> tuple[int, int]:
            ended = [
                db.execute(sql, (email,)).fetchall()
                for sql in (
                    "DELETE FROM admin_sessions WHERE email = ? RETURNING expires_at",
                    "DELETE FROM admin_codes WHERE email = ? RETURNING expires_at",
                )
            ]
            sessions, codes = (sum(row["expires_at"] > now for row in rows) for rows in ended)
            return sessions, codes

        return await self._transact(delete)

    async def keep_admin_signins(self, emails: Sequence[str]) -> None:
        kept = json.dumps(list(emails))

        def keep(db: sqlite3.Connection) -> None:
            for sql in (
                "DELETE FROM admin_sessions WHERE email NOT IN (SELECT value FROM json_each(?))",
                "DELETE FROM admin_codes WHERE email NOT IN (SELECT value FROM json_each(?))",
            ):
                db.execute(sql, (kept,))

        await self._transact(keep)

    # ---- signing in through an identity provider

    async def tenant_for_email(self, email: str, *, name: str) -> Tenant:
        made = Tenant(id=new_id("ten"), name=name, created_at=self._now(), email=email)

        def find_or_make(db: sqlite3.Connection) -> Tenant:
            found = db.execute(TENANT_BY_EMAIL, {"email": email}).fetchone()
            if found is not None:
                return _tenant(found)
            db.execute(
                "INSERT INTO tenants (id, name, created_at, email, name_folded, email_compared)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    made.id,
                    made.name,
                    _micros(made.created_at),
                    made.email,
                    name.casefold(),
                    compared(email),
                ),
            )
            return made

        return await self._transact(find_or_make)

    async def create_pending_sign_in(
        self, pending: PendingSignIn, *, browser: str, ttl_s: float
    ) -> str:
        state, now = new_secret(SIGNIN_STATE_PREFIX), self._now()

        def create(db: sqlite3.Connection) -> None:
            db.execute("DELETE FROM signin_states WHERE expires_at <= ?", (_micros(now),))
            db.execute(
                "INSERT INTO signin_states"
                " (state_hash, browser_hash, nonce, verifier, return_to, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    hash_secret(state),
                    hash_secret(browser),
                    pending.nonce,
                    pending.verifier,
                    pending.return_to,
                    _micros(now + timedelta(seconds=ttl_s)),
                ),
            )

        await self._transact(create)
        return state

    async def redeem_pending_sign_in(self, state: str, *, browser: str) -> PendingSignIn | None:
        rows = await self._write(
            "DELETE FROM signin_states WHERE state_hash = ? AND browser_hash = ?"
            " AND expires_at > ? RETURNING nonce, verifier, return_to",
            hash_secret(state),
            hash_secret(browser),
            _micros(self._now()),
        )
        if not rows:
            return None
        row = rows[0]
        return PendingSignIn(
            nonce=row["nonce"], verifier=row["verifier"], return_to=row["return_to"]
        )

    async def create_browser_session(
        self, tenant_id: str, *, email: str, name: str, verified: bool, session_s: float
    ) -> tuple[BrowserSession, str]:
        token, now = new_secret(SIGNIN_SESSION_PREFIX), self._now()
        session = BrowserSession(
            tenant_id=tenant_id,
            email=email,
            name=name,
            verified=verified,
            created_at=now,
            expires_at=now + timedelta(seconds=session_s),
        )

        def create(db: sqlite3.Connection) -> None:
            _require_tenant(db, tenant_id)
            db.execute("DELETE FROM browser_sessions WHERE expires_at <= ?", (_micros(now),))
            db.execute(
                "INSERT INTO browser_sessions"
                " (token_hash, tenant_id, email, name, verified, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    hash_secret(token),
                    tenant_id,
                    email,
                    name,
                    verified,
                    _micros(session.created_at),
                    _micros(session.expires_at),
                ),
            )

        await self._transact(create)
        return session, token

    async def get_browser_session(self, token: str) -> BrowserSession | None:
        rows = await self._read(
            "SELECT * FROM browser_sessions WHERE token_hash = ? AND expires_at > ?",
            hash_secret(token),
            _micros(self._now()),
        )
        return _browser_session(rows[0]) if rows else None

    async def delete_browser_session(self, token: str) -> None:
        await self._write("DELETE FROM browser_sessions WHERE token_hash = ?", hash_secret(token))

    async def list_browser_sessions(self) -> list[BrowserSession]:
        rows = await self._read(
            "SELECT * FROM browser_sessions WHERE expires_at > ? ORDER BY created_at, email",
            _micros(self._now()),
        )
        return [_browser_session(row) for row in rows]

    async def delete_browser_sessions(
        self, *, email: str | None = None, tenant_id: str | None = None
    ) -> int:
        now = _micros(self._now())
        rows = await self._write(
            "DELETE FROM browser_sessions WHERE email = ? OR tenant_id = ? RETURNING expires_at",
            email,
            tenant_id,
        )
        return sum(row["expires_at"] > now for row in rows)

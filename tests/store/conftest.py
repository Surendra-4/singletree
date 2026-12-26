"""Every store behind one fixture, so one set of contract tests runs against all of them."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
import asyncpg
import pytest

from singletree.events import SessionConfig, UserMessage
from singletree.protocols import EventStore, SessionRecord
from singletree.store import memory, postgres, sqlite
from singletree.store.memory import MemoryStore
from singletree.store.postgres import PostgresStore
from singletree.store.sqlite import SqliteStore


class Clock:
    """A clock the test moves. Each reading is later than the last, so two writes never tie."""

    def __init__(self) -> None:
        self._start = datetime(2026, 1, 1, tzinfo=UTC)
        self._elapsed = timedelta()

    def now(self) -> datetime:
        self._elapsed += timedelta(microseconds=1)
        return self._start + self._elapsed

    def monotonic(self) -> float:
        return (self.now() - self._start).total_seconds()

    async def advance(self, seconds: float) -> None:
        self._elapsed += timedelta(seconds=seconds)


@dataclass(frozen=True)
class Database:
    """A fresh database that holds no schema yet."""

    # A new store on it, as another process would get. The argument is the most sessions of
    # one tenant it leases at once, when it has such a cap.
    open: Callable[..., Awaitable[EventStore]]
    dump: Callable[[], Awaitable[str]]  # every row of every table, as text
    elapse: Callable[[float], Awaitable[None]]  # let this much lease time pass


@dataclass(frozen=True)
class Backend:
    """A migrated store that is ready to use."""

    store: EventStore
    dump: Callable[[], Awaitable[str]]
    elapse: Callable[[float], Awaitable[None]]


@contextlib.asynccontextmanager
async def _sqlite_database(directory: Path) -> AsyncIterator[Database]:
    path = directory / "singletree.db"
    clock = Clock()

    async def dump() -> str:
        async with aiosqlite.connect(path) as db:
            tables = await db.execute_fetchall(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
            rows = [await db.execute_fetchall(f"SELECT * FROM {name}") for (name,) in tables]
        return repr(rows)

    def open_store(cap: int | None = None) -> Awaitable[EventStore]:
        return SqliteStore.open(path, now=clock.now, max_leased_per_tenant=cap)

    yield Database(open_store, dump, clock.advance)


@contextlib.asynccontextmanager
async def _postgres_database() -> AsyncIterator[Database]:
    """A schema of its own inside the test database, dropped afterwards."""
    url = os.environ.get("TEST_SINGLETREE_POSTGRES_URL")
    if url is None:
        pytest.skip("TEST_SINGLETREE_POSTGRES_URL is not set")
    schema = f"test_{uuid.uuid4().hex}"
    dsn = f"{url}{'&' if '?' in url else '?'}search_path={schema}"
    admin = await asyncpg.connect(dsn)

    async def dump() -> str:
        tables = await admin.fetch(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = $1", schema
        )
        rows = [await admin.fetch(f"SELECT t::text FROM {name} AS t") for (name,) in tables]
        return repr(rows)

    def open_store(cap: int | None = None) -> Awaitable[EventStore]:
        return PostgresStore.open(dsn, pool_size=6, max_leased_per_tenant=cap)

    try:
        await admin.execute(f"CREATE SCHEMA {schema}")
        try:
            yield Database(open_store, dump, asyncio.sleep)
        finally:
            await admin.execute(f"DROP SCHEMA {schema} CASCADE")
    finally:
        await admin.close()


def _database(kind: str, directory: Path) -> contextlib.AbstractAsyncContextManager[Database]:
    return _sqlite_database(directory) if kind == "sqlite" else _postgres_database()


_POSTGRES = pytest.param("postgres", marks=pytest.mark.postgres)
CAP = 2  # sessions of one tenant that a `capped` store leases at once


@pytest.fixture(params=["sqlite", _POSTGRES])
async def database(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Database]:
    async with _database(request.param, tmp_path) as database:
        yield database


@pytest.fixture
async def postgres(request: pytest.FixtureRequest) -> AsyncIterator[Database]:
    """A PostgreSQL database, for what only several processes on one database can show."""
    async with _postgres_database() as database:
        yield database


@contextlib.asynccontextmanager
async def _backend(kind: str, directory: Path, cap: int | None) -> AsyncIterator[Backend]:
    if kind == "memory":
        clock = Clock()
        memory = MemoryStore(now=clock.now, monotonic=clock.monotonic, max_leased_per_tenant=cap)

        async def dump() -> str:
            return repr(vars(memory))

        yield Backend(memory, dump, clock.advance)
        return
    async with _database(kind, directory) as database:
        store = await database.open(cap)
        try:
            await store.migrate()
            yield Backend(store, database.dump, database.elapse)
        finally:
            await store.close()


@pytest.fixture(params=["memory", "sqlite", _POSTGRES])
async def backend(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Backend]:
    async with _backend(request.param, tmp_path, None) as backend:
        yield backend


@pytest.fixture(params=["memory", "sqlite", _POSTGRES])
async def capped(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[Backend]:
    """A store that leases at most CAP sessions of one tenant at once."""
    async with _backend(request.param, tmp_path, CAP) as backend:
        yield backend


async def add_tenants(store: EventStore, *tenant_ids: str) -> None:
    """Tenants whose ids a test can write down."""
    for tenant_id in tenant_ids:
        with pytest.MonkeyPatch.context() as patch:
            for module in (memory, postgres, sqlite):
                patch.setattr(module, "new_id", lambda _, tenant_id=tenant_id: tenant_id)
            await store.create_tenant(tenant_id)


def message(name: object) -> UserMessage:
    return UserMessage(message_id=f"m-{name}", text=f"text {name}")


async def new_session(store: EventStore, *, tenant_id: str | None = None) -> SessionRecord:
    if tenant_id is None:
        tenant_id = (await store.create_tenant("acme")).id
    return await store.create_session(tenant_id, SessionConfig())


async def queued_session(store: EventStore, *, tenant_id: str | None = None) -> SessionRecord:
    """A session holding one user message that no worker has processed."""
    session = await new_session(store, tenant_id=tenant_id)
    await store.append(session.id, [message("first")], wake=True)
    return session

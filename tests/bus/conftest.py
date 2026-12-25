"""Both buses behind one fixture, and a migrated PostgreSQL schema for the tests that need one."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass

import asyncpg
import pytest

from singletree.bus.memory import MemoryBus
from singletree.bus.postgres import PostgresBus
from singletree.events import BusItem, Delta
from singletree.protocols import Bus
from singletree.store.postgres import PostgresStore

WAIT_S = 10.0  # how long a test waits for something that should happen at once
FLUSH_S = 0.01


@dataclass(frozen=True)
class Postgres:
    """A migrated schema of its own inside the test database."""

    dsn: str
    store: PostgresStore
    admin: asyncpg.Connection  # for what the tests do behind the bus's back
    open_bus: Callable[..., Awaitable[PostgresBus]]  # a bus as one more process would open it


@contextlib.asynccontextmanager
async def _postgres() -> AsyncIterator[Postgres]:
    url = os.environ.get("SINGLETREE_TEST_POSTGRES_URL")
    if url is None:
        pytest.skip("SINGLETREE_TEST_POSTGRES_URL is not set")
    schema = f"test_{uuid.uuid4().hex}"
    dsn = f"{url}{'&' if '?' in url else '?'}search_path={schema}"
    buses: list[PostgresBus] = []

    async def open_bus(*, flush_s: float = FLUSH_S) -> PostgresBus:
        buses.append(await PostgresBus.open(dsn, flush_s=flush_s))
        return buses[-1]

    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE SCHEMA {schema}")
        store = await PostgresStore.open(dsn, pool_size=2)
        try:
            await store.migrate()
            yield Postgres(dsn, store, admin, open_bus)
        finally:
            await asyncio.gather(store.close(), *(bus.close() for bus in buses))
            await admin.execute(f"DROP SCHEMA {schema} CASCADE")
    finally:
        await admin.close()


@pytest.fixture
async def postgres() -> AsyncIterator[Postgres]:
    async with _postgres() as postgres:
        yield postgres


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.postgres)])
async def bus(request: pytest.FixtureRequest) -> AsyncIterator[Bus]:
    if request.param == "memory":
        memory = MemoryBus()
        yield memory
        await memory.close()
    else:
        async with _postgres() as postgres:
            yield await postgres.open_bus()


async def take(items: AsyncIterator[BusItem], count: int) -> list[BusItem]:
    """The next `count` items; fails instead of hanging when they do not come."""
    async with asyncio.timeout(WAIT_S):
        return [await anext(items) for _ in range(count)]


async def rest(items: AsyncIterator[BusItem]) -> list[BusItem]:
    """Everything up to the end of the iterator; fails instead of hanging when it never ends."""
    async with asyncio.timeout(WAIT_S):
        return [item async for item in items]


async def inflight_becomes(bus: Bus, session_id: str, expected: Sequence[Delta]) -> None:
    """A bus may take a moment to make in-flight output readable; wait for it, not forever."""
    async with asyncio.timeout(WAIT_S):
        # Polling on purpose: nothing signals that a bus has flushed.
        while list(await bus.inflight(session_id)) != list(expected):  # noqa: ASYNC110
            await asyncio.sleep(0.005)

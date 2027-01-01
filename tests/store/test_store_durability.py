"""Migrations, reopening a database, and picking a store from a URL."""

from __future__ import annotations

import asyncio
import os
from datetime import date
from itertools import takewhile
from pathlib import Path

import aiosqlite
import pytest

from singletree.metrics import Metrics
from singletree.protocols import Overloaded
from singletree.store import open_store
from singletree.store import postgres as postgres_store
from singletree.store import sqlite as sqlite_store
from singletree.store.memory import MemoryStore
from singletree.store.migrations import FOLDED_TENANTS, Migration, SchemaTooNew, load_migrations
from singletree.store.postgres import PostgresStore
from singletree.store.sqlite import SqliteStore

from .conftest import Database, _postgres_database, message, queued_session


@pytest.mark.parametrize("backend_name", ["sqlite", "postgres"])
def test_migrations_are_numbered_from_one_without_gaps(backend_name: str) -> None:
    migrations = load_migrations(backend_name)

    assert [migration.version for migration in migrations] == list(range(1, len(migrations) + 1))
    assert all(migration.name and migration.sql.strip() for migration in migrations)


async def test_migrate_records_each_migration_once(database: Database) -> None:
    store = await database.open()
    try:
        await store.migrate()
        after_first = await database.dump()
        await store.migrate()

        assert await database.dump() == after_first
        assert "initial" in after_first
        assert await store.get_tenant("ten_missing") is None
    finally:
        await store.close()


async def test_a_migration_that_changes_no_table_is_applied_like_any_other(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a change to a stored shape ships with when the tables stay as they are. A comment
    alone will not do: asyncpg fails on a text without a statement."""
    nothing = "-- Budgets has a new field, max_cost.\nSELECT 1;\n"

    def one_more(backend: str) -> list[Migration]:
        known = load_migrations(backend)
        return [*known, Migration(known[-1].version + 1, "only_a_shape", nothing)]

    for module in (sqlite_store, postgres_store):
        monkeypatch.setattr(module, "load_migrations", one_more)
    store = await database.open()
    try:
        await store.migrate()
        await store.migrate()

        assert (await database.dump()).count("only_a_shape") == 1
    finally:
        await store.close()


async def test_processes_that_start_together_migrate_once(database: Database) -> None:
    stores = await asyncio.gather(*(database.open() for _ in range(5)))
    try:
        await asyncio.gather(*(store.migrate() for store in stores))

        tenant = await stores[0].create_tenant("acme")
        assert await stores[4].get_tenant(tenant.id) == tenant
        assert (await database.dump()).count("initial") == 1
    finally:
        await asyncio.gather(*(store.close() for store in stores))


async def test_a_build_older_than_the_schema_refuses_to_start_and_changes_nothing(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = await database.open()
    try:
        await store.migrate()
        before = await database.dump()
        latest: list[int] = []

        def one_fewer(backend: str) -> list[Migration]:
            migrations = load_migrations(backend)
            latest[:] = [migrations[-1].version]
            return migrations[:-1]

        for module in (sqlite_store, postgres_store):
            monkeypatch.setattr(module, "load_migrations", one_fewer)

        with pytest.raises(SchemaTooNew) as refused:
            await store.migrate()

        message = str(refused.value)
        assert f"has schema version {latest[0]}" in message
        assert f"knows versions up to {latest[0] - 1}" in message
        assert "Start the newer build again, or go back to a backup" in message
        assert await database.dump() == before
    finally:
        await store.close()


async def test_tenants_from_before_names_were_folded_are_found_and_sorted_after_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def before_folding(backend: str) -> list[Migration]:
        migrations = load_migrations(backend)
        return list(takewhile(lambda migration: migration.name != FOLDED_TENANTS, migrations))

    store = await database.open()
    try:
        with monkeypatch.context() as patched:
            for module in (sqlite_store, postgres_store):
                patched.setattr(module, "load_migrations", before_folding)
            await store.migrate()
        for tenant_id, name, email in (
            ("ten_1", "émile", None),
            ("ten_2", "Bea", "Straße@Example.com"),
            ("ten_3", "adam", None),
        ):
            if isinstance(store, SqliteStore):
                await store._write(
                    "INSERT INTO tenants (id, name, created_at, email) VALUES (?, ?, 0, ?)",
                    tenant_id,
                    name,
                    email,
                )
            else:
                assert isinstance(store, PostgresStore)
                await store._fetch(
                    "INSERT INTO tenants (id, name, email) VALUES ($1, $2, $3)",
                    tenant_id,
                    name,
                    email,
                )
        await store.migrate()

        assert (await store.tenant_for_email("strasse@example.com", name="x")).id == "ten_2"
        page = await store.page_tenant_stats(
            today=date(2026, 1, 1), search="", sort="name", descending=False, after=None, limit=9
        )
        assert [stats.tenant.id for stats in page.stats] == ["ten_3", "ten_2", "ten_1"]
        found = await store.page_tenant_stats(
            today=date(2026, 1, 1), search="bea", sort="name", descending=False, after=None, limit=9
        )
        assert [stats.tenant.id for stats in found.stats] == ["ten_2"]
    finally:
        await store.close()


async def test_data_and_leases_survive_a_restart(database: Database) -> None:
    store = await database.open()
    try:
        await store.migrate()
        session = await queued_session(store)
        key, secret = await store.create_api_key(session.tenant_id)
        await store.claim("w1", lease_s=30)
        log = await store.read(session.id)
        record = await store.get_session(session.id)
    finally:
        await store.close()

    reopened = await database.open()
    try:
        await reopened.migrate()

        assert await reopened.read(session.id) == log
        assert await reopened.get_session(session.id) == record
        assert await reopened.get_api_key(key.id) == key
        assert await reopened.resolve_api_key(secret) is not None
        assert await reopened.claim("w2", lease_s=30) == []
        assert [e.seq for e in await reopened.append(session.id, [message(2)], writer="w1")] == [3]
    finally:
        await reopened.close()


async def test_sqlite_store_keeps_its_file_in_wal_mode(tmp_path: Path) -> None:
    path = tmp_path / "singletree.db"
    store = await SqliteStore.open(path)
    try:
        await store.migrate()
        async with aiosqlite.connect(path) as db:
            assert await db.execute_fetchall("PRAGMA journal_mode") == [("wal",)]
    finally:
        await store.close()


async def test_open_store_picks_the_store_from_the_url(tmp_path: Path) -> None:
    memory = await open_store("memory://")
    sqlite = await open_store(f"sqlite:///{tmp_path}/made/on/demand/singletree.db")
    try:
        assert isinstance(memory, MemoryStore)
        assert isinstance(sqlite, SqliteStore)
        await sqlite.migrate()
        assert (tmp_path / "made/on/demand/singletree.db").is_file()
    finally:
        await sqlite.close()


@pytest.mark.postgres
async def test_open_store_opens_postgresql() -> None:
    url = os.environ.get("TEST_SINGLETREE_POSTGRES_URL")
    if url is None:
        pytest.skip("TEST_SINGLETREE_POSTGRES_URL is not set")

    store = await open_store(url)
    try:
        assert isinstance(store, PostgresStore)
    finally:
        await store.close()


@pytest.mark.parametrize("url", ["sqlite:///", "sqlite:///:memory:"])
async def test_open_store_refuses_sqlite_without_a_file(url: str) -> None:
    with pytest.raises(ValueError, match="memory://"):
        await open_store(url)


async def test_open_store_does_not_repeat_a_password_it_cannot_use() -> None:
    with pytest.raises(ValueError, match="'mysql'") as refused:
        await open_store("mysql://admin:hunter2@db.example/singletree")

    assert "hunter2" not in str(refused.value)


@pytest.mark.postgres
async def test_postgresql_with_every_connection_taken_is_overloaded_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Waiting out the deadline for a connection is not a fault of the operation, and the
    server must be able to say so: it answers 503, not 500."""
    monkeypatch.setattr(postgres_store, "ACQUIRE_TIMEOUT_S", 0.05)
    async with _postgres_database() as database:
        store = await database.open()
        try:
            assert isinstance(store, PostgresStore)
            store._metrics = metrics = Metrics()
            await store.migrate()
            taken = [await store._pool.acquire() for _ in range(store._pool.get_max_size())]

            with pytest.raises(Overloaded) as refused:
                await store.get_tenant("ten_1")
            assert refused.value.retry_after_s > 0
            assert metrics.registry.get_sample_value("singletree_store_overloaded_total") == 1

            for connection in taken:
                await store._pool.release(connection)
            assert await store.get_tenant("ten_1") is None
        finally:
            await store.close()

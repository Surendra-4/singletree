"""One deployment per store, that a test can fill, back up, wipe and restore."""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sqlite3
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import asyncpg
import pytest

from singletree import cli
from singletree.config import SandboxConfig, ServerConfig
from singletree.protocols import EventStore
from singletree.store import open_store


@dataclass(frozen=True)
class Deployment:
    """A database and a sandbox root, both empty. Backup and restore block and run their own
    event loop, so these tests are plain functions and `use` runs what needs the store."""

    config: ServerConfig
    rows: Callable[[], dict[str, list[str]]]  # every table with its rows as text
    execute: Callable[[str], object]  # run SQL statements, past the store
    drop_database: Callable[[], None]

    @property
    def root(self) -> Path:
        return self.config.sandbox.root

    def use[T](self, work: Callable[[EventStore], Awaitable[T]]) -> T:
        """Run `work` on the store, opened and migrated as a server opens it."""

        async def run() -> T:
            store = await open_store(self.config.database_url)
            try:
                await store.migrate()
                return await work(store)
            finally:
                await store.close()

        return asyncio.run(run())

    def wipe(self) -> None:
        self.drop_database()
        shutil.rmtree(self.root, ignore_errors=True)


def _config(directory: Path, database_url: str) -> ServerConfig:
    return ServerConfig(
        database_url=database_url,
        sandbox=SandboxConfig(driver="unsafe-process", root=directory / "data" / "workspaces"),
    )


def _sqlite(directory: Path) -> Deployment:
    path = directory / "data" / "singletree.db"

    def rows() -> dict[str, list[str]]:
        with contextlib.closing(sqlite3.connect(path)) as db:
            names = [n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {n: sorted(repr(r) for r in db.execute(f"SELECT * FROM {n}")) for n in names}

    def execute(sql: str) -> None:
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.executescript(sql)

    def drop() -> None:
        for file in path.parent.glob("singletree.db*"):
            file.unlink()

    return Deployment(_config(directory, f"sqlite:///{path}"), rows, execute, drop)


@pytest.fixture
def postgres(tmp_path: Path) -> Iterator[Deployment]:
    """A schema of its own in the test database, dropped afterwards."""
    url = os.environ.get("TEST_SINGLETREE_POSTGRES_URL")
    if url is None:
        pytest.skip("TEST_SINGLETREE_POSTGRES_URL is not set")
    schema = f"backup_{uuid.uuid4().hex}"
    dsn = f"{url}{'&' if '?' in url else '?'}search_path={schema}"

    def on_database[T](work: Callable[[asyncpg.Connection], Awaitable[T]]) -> T:
        async def run() -> T:
            conn = await asyncpg.connect(dsn)
            try:
                return await work(conn)
            finally:
                await conn.close()

        return asyncio.run(run())

    async def read(conn: asyncpg.Connection) -> dict[str, list[str]]:
        tables = await conn.fetch(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = $1", schema
        )
        return {
            name: sorted(r[0] for r in await conn.fetch(f"SELECT t::text FROM {name} AS t"))
            for (name,) in tables
        }

    def execute(sql: str) -> None:
        on_database(lambda conn: conn.execute(sql))

    def drop() -> None:
        execute(f"DROP SCHEMA {schema} CASCADE; CREATE SCHEMA {schema}")

    execute(f"CREATE SCHEMA {schema}")
    try:
        yield Deployment(_config(tmp_path, dsn), lambda: on_database(read), execute, drop)
    finally:
        execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def sqlite(tmp_path: Path) -> Deployment:
    return _sqlite(tmp_path)


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def deployment(request: pytest.FixtureRequest) -> Deployment:
    found: Deployment = request.getfixturevalue(request.param)
    return found


@pytest.fixture
def main(sqlite: Deployment, monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
    """The `singletree` command, configured for the SQLite deployment by its environment."""
    monkeypatch.setenv("SINGLETREE_DATABASE_URL", sqlite.config.database_url)
    monkeypatch.setenv("SINGLETREE_SANDBOX__ROOT", str(sqlite.root))
    monkeypatch.setenv("SINGLETREE_SANDBOX__DRIVER", "unsafe-process")
    return lambda *arguments: cli.main(list(arguments))

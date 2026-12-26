"""The PostgreSQL half of a backup: one file per table, in COPY's text format.

The copy goes through the server's own connection library, not through `pg_dump`: that would
have to be installed wherever Singletree runs, in a version no older than the database server.
What is lost is nothing Singletree has: the schema is not in the backup because this build can
make any version of it from its migrations. All tables are read in one REPEATABLE READ
transaction, so they show the database at one moment, and nobody waits for it. The text format
is the one PostgreSQL promises to read back in any later version.

Which tables there are is read from the migrations too, so a new one needs no change here, and a
table of someone else in the same schema is neither copied nor dropped. Tables come in the order
they were created in, so a row never arrives before the row it refers to. UNLOGGED tables hold
only what a crash may lose, and are left out.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg

from singletree.backup.format import BackupError, Dump, Manifest, StoreKind
from singletree.bus.postgres import LISTEN_APPLICATION_NAME
from singletree.pgpool import CONNECT_TIMEOUT_S
from singletree.store.migrations import SchemaTooNew, load_migrations, outstanding
from singletree.store.postgres import migrate_schema

type _Connection = asyncpg.Connection[asyncpg.Record]

_TABLE = re.compile(r"^CREATE (UNLOGGED )?TABLE (?:IF NOT EXISTS )?(\w+)", re.MULTILINE)
_FUNCTION = re.compile(r"^CREATE (?:OR REPLACE )?FUNCTION (\w+)", re.MULTILINE)


class PostgresDatabase:
    kind: StoreKind = "postgres"

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def dump(self, directory: Path) -> Dump:
        return asyncio.run(self._dump(directory))

    def session_ids(self) -> set[str]:
        return asyncio.run(self._session_ids())

    def require_free(self, *, replace: bool) -> None:
        asyncio.run(self._require_free(replace))

    def load(self, directory: Path, manifest: Manifest, *, replace: bool) -> None:
        asyncio.run(self._load(directory, manifest, replace))

    async def _dump(self, directory: Path) -> Dump:
        async with (
            self._connected() as conn,
            conn.transaction(isolation="repeatable_read", readonly=True),
        ):
            version = await _schema_version(conn)
            if version is None:
                raise BackupError("the database holds no Singletree tables")
            rows = {}
            for table in _kept_tables(version):
                done = await conn.copy_from_table(
                    table, output=directory / f"{table}.copy", format="text"
                )
                rows[table] = _rows(done)
            return Dump(version, rows, sorted(await _sessions(conn)))

    async def _session_ids(self) -> set[str]:
        async with self._connected() as conn:
            return await _sessions(conn)

    async def _require_free(self, replace: bool) -> None:
        async with self._connected() as conn:
            await _check_free(conn, replace)

    async def _load(self, directory: Path, manifest: Manifest, replace: bool) -> None:
        async with self._connected() as conn, conn.transaction():
            await _check_free(conn, replace)
            await _drop_schema(conn)
            # The tables as they were when the backup was made, and with their rows in them the
            # migrations since, as they would have run on the original.
            await migrate_schema(conn, upto=manifest.schema_version)
            for table in _kept_tables(manifest.schema_version):
                done = await conn.copy_to_table(
                    table, source=directory / f"{table}.copy", format="text"
                )
                if _rows(done) != manifest.tables.get(table):
                    raise BackupError(
                        f"{table}.copy in the backup holds {_rows(done)} rows and backup.json "
                        f"says {manifest.tables.get(table)}: the backup is not whole"
                    )
            await conn.execute(
                "DELETE FROM sessions WHERE id = ANY($1::text[])", list(manifest.deleted_meanwhile)
            )
            await migrate_schema(conn)

    @contextlib.asynccontextmanager
    async def _connected(self) -> AsyncIterator[_Connection]:
        conn = await asyncpg.connect(
            self._dsn,
            timeout=CONNECT_TIMEOUT_S,
            # Any other style writes times that a server with another setting reads differently.
            server_settings={"application_name": "singletree-backup", "datestyle": "ISO"},
        )
        try:
            yield conn
        finally:
            await conn.close(timeout=CONNECT_TIMEOUT_S)


async def _schema_version(conn: _Connection) -> int | None:
    """The version of the schema, or None when Singletree has never used this one. Raises
    SchemaTooNew: which tables a newer build has made is not known here."""
    if await conn.fetchval("SELECT to_regclass('schema_migrations')") is None:
        return None
    rows = await conn.fetch("SELECT version FROM schema_migrations")
    applied = {row["version"] for row in rows}
    outstanding(load_migrations("postgres"), applied)
    return max(applied, default=None)


async def _sessions(conn: _Connection) -> set[str]:
    return {row["id"] for row in await conn.fetch("SELECT id FROM sessions")}


async def _check_free(conn: _Connection, replace: bool) -> None:
    try:
        version = await _schema_version(conn)
    except SchemaTooNew as error:
        raise BackupError(
            "a newer build of Singletree has used this database, and this build does not know "
            "everything that one added, so it cannot clear it. Restore to a new, empty database"
        ) from error
    held = []
    for table in _kept_tables(version or 0):
        if await conn.fetchval(f"SELECT EXISTS (SELECT FROM {table})"):  # noqa: S608 - ours
            held.append(table)
    if held and not replace:
        raise BackupError(
            f"the database already holds data ({', '.join(held)}). Restore to an empty "
            "database, or add --replace to overwrite what is there"
        )
    # Also when the database is empty: its workers would take up the restored runs before the
    # files of their sessions are in place.
    if await conn.fetchval(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND application_name = $1",
        LISTEN_APPLICATION_NAME,
    ):
        raise BackupError("a server is connected to the database. Stop it before restoring")


async def _drop_schema(conn: _Connection) -> None:
    """Drop what this build's migrations have made of the schema so far, and nothing else."""
    version = await _schema_version(conn)
    if version is None:
        return
    sql = _migrations_upto(version)
    tables = ["schema_migrations", *(name for _, name in _TABLE.findall(sql))]
    await conn.execute(f"DROP TABLE {', '.join(tables)}")
    await conn.execute(f"DROP FUNCTION {', '.join(dict.fromkeys(_FUNCTION.findall(sql)))}")


def _kept_tables(version: int) -> list[str]:
    """The tables that schema version `version` has and a crash keeps, oldest first."""
    return [name for unlogged, name in _TABLE.findall(_migrations_upto(version)) if not unlogged]


def _migrations_upto(version: int) -> str:
    return "\n".join(m.sql for m in load_migrations("postgres") if m.version <= version)


def _rows(command_status: str) -> int:
    """From what PostgreSQL answers to a COPY: `COPY 12`."""
    return int(command_status.rpartition(" ")[2])

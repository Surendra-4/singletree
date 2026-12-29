"""The SQLite half of a backup: the whole database in one file.

The copy is made with VACUUM INTO on a connection that can only read. It is one read
transaction, so in WAL mode the server goes on writing and the copy is the database at one
moment; copying the file of a live database is not safe. Unlike the online backup API it writes
only what the database still holds: pages freed by a deletion, with what was deleted still in
them, stay out of the backup.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Collection
from contextlib import closing
from pathlib import Path
from typing import Literal

from singletree.backup.format import BackupError, Dump, Manifest, StoreKind
from singletree.store.sqlite import SqliteStore

_FILE = "singletree.db"
# Who is signed in, to the admin page or through an identity provider, the links not used yet and
# the sign-ins under way: no backup holds them, so a restore brings no sign-in back. (In
# PostgreSQL these tables are UNLOGGED, which leaves them out there.)
_SIGN_INS = ("admin_codes", "admin_sessions", "signin_states", "browser_sessions")


class SqliteDatabase:
    kind: StoreKind = "sqlite"

    def __init__(self, path: Path) -> None:
        self._path = path

    def dump(self, directory: Path) -> Dump:
        if not self._path.is_file():
            raise BackupError(f"there is no database at {self._path}")
        copy = directory / _FILE
        with closing(_connect(self._path, "ro")) as db:
            if not _holds(db, "schema_migrations"):
                raise BackupError(f"{self._path} is not a Singletree database")
            db.execute("VACUUM INTO ?", (str(copy),))
        with closing(_connect(copy, "rw")) as db:
            for table in _SIGN_INS:
                if _holds(db, table):  # not in a database from before them
                    db.execute(f"DELETE FROM {table}")  # noqa: S608 - ours
            ((version,),) = db.execute("SELECT max(version) FROM schema_migrations")
            return Dump(version, _row_counts(db), sorted(_session_ids(db)))

    def session_ids(self) -> set[str]:
        with closing(_connect(self._path, "ro")) as db:
            return _session_ids(db)

    def require_free(self, *, replace: bool) -> None:
        if not self._path.exists():
            return
        with closing(_connect(self._path, "rw")) as db:
            if not replace and any(_row_counts(db).values()):
                raise BackupError(
                    f"{self._path} already holds data. Restore to a database_url that names no "
                    "file yet, or add --replace to overwrite what is there"
                )
            try:
                _leave_wal_mode(db)
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode & 0xFF != sqlite3.SQLITE_BUSY:
                    raise
                raise BackupError(
                    f"{self._path} is in use. Stop the server before restoring"
                ) from error

    def load(self, directory: Path, manifest: Manifest, *, replace: bool) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".restoring-", dir=self._path.parent) as staging:
            staged = Path(staging, _FILE)
            shutil.copyfile(directory / _FILE, staged)
            with closing(_connect(staged, "rw")) as db:
                _require_whole(db, manifest)
                _delete_sessions(db, manifest.deleted_meanwhile)
            asyncio.run(_migrate(staged))
            with closing(_connect(staged, "rw")) as db:
                _leave_wal_mode(db)
            self.require_free(replace=replace)
            # Left behind by a database that was deleted without them, these would be applied to
            # the new one.
            for suffix in ("-wal", "-shm"):
                self._path.with_name(self._path.name + suffix).unlink(missing_ok=True)
            os.replace(staged, self._path)


async def _migrate(path: Path) -> None:
    store = await SqliteStore.open(path)
    try:
        await store.migrate()
    finally:
        await store.close()


def _connect(path: Path, mode: Literal["ro", "rw"]) -> sqlite3.Connection:
    """Open an existing file; neither mode creates one."""
    uri = f"{path.resolve().as_uri()}?mode={mode}"
    db = sqlite3.connect(uri, uri=True, isolation_level=None)
    # Overwrite what is deleted, as the server does. VACUUM INTO writes its file the same way:
    # without this it leaves stale copies of rows where it split a page, and no deletion from the
    # restored file would reach those.
    db.execute("PRAGMA secure_delete = ON").fetchall()
    return db


def _leave_wal_mode(db: sqlite3.Connection) -> None:
    """Put everything into the one file. That takes the file for this connection alone, so it
    fails while a server has it open; the server goes back to WAL mode when it starts."""
    db.execute("PRAGMA journal_mode = DELETE")


def _holds(db: sqlite3.Connection, table: str) -> bool:
    found = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
    return found.fetchone() is not None


def _row_counts(db: sqlite3.Connection) -> dict[str, int]:
    """The rows in every table a backup keeps: all but the record of migrations and who is
    signed in."""
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table'"
        " AND name NOT LIKE 'sqlite~_%' ESCAPE '~' AND name <> 'schema_migrations' ORDER BY name"
    ).fetchall()
    counts: dict[str, int] = {}
    for (name,) in tables:
        if name in _SIGN_INS:
            continue
        ((counts[name],),) = db.execute(f'SELECT count(*) FROM "{name}"')  # noqa: S608 - ours
    return counts


def _session_ids(db: sqlite3.Connection) -> set[str]:
    return {session_id for (session_id,) in db.execute("SELECT id FROM sessions")}


def _require_whole(db: sqlite3.Connection, manifest: Manifest) -> None:
    ((verdict,), *_) = db.execute("PRAGMA integrity_check").fetchall()
    if verdict != "ok":
        raise BackupError(f"the database in the backup is damaged: {verdict}")
    if (counts := _row_counts(db)) != manifest.tables:
        raise BackupError(
            f"the database in the backup is not the one backup.json describes: it has the rows "
            f"{counts}, not {manifest.tables}"
        )


def _delete_sessions(db: sqlite3.Connection, session_ids: Collection[str]) -> None:
    db.execute("PRAGMA foreign_keys = ON")
    db.executemany("DELETE FROM sessions WHERE id = ?", [(sid,) for sid in session_ids])

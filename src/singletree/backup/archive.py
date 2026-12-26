"""Makes a backup of a deployment, and puts one back.

Both are for the command line: they block, and nothing else runs beside them.
"""

from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import tempfile
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
from pydantic import ValidationError

from singletree import __version__
from singletree.backup.files import Tally, copy_sessions, replace_sessions, sessions_in
from singletree.backup.format import BackupError, Database, Manifest
from singletree.backup.postgres import PostgresDatabase
from singletree.backup.sqlite import SqliteDatabase
from singletree.config import SandboxConfig, ServerConfig
from singletree.sandbox.docker import DockerSandboxProvider
from singletree.sandbox.snapshots import remove_tree
from singletree.store.migrations import load_migrations

_MANIFEST = "backup.json"
_DATABASE = "database"
_FILES = "files"


def write_backup(config: ServerConfig, directory: Path) -> Manifest:
    """Back up the database and the session files that `config` names into `directory`, which
    must be empty or not exist. The server may be running. A backup that fails is removed."""
    with _faults_explained():
        database = _database(config.database_url)
        directory = directory.resolve()
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if any(directory.iterdir()):
            raise BackupError(f"{directory} is not empty. Name a new directory for each backup")
        try:
            return _write(config, database, directory)
        except BaseException:
            for part in (_DATABASE, _FILES, _MANIFEST):
                remove_tree(directory / part)
            raise


def restore_backup(config: ServerConfig, directory: Path, *, replace: bool = False) -> Manifest:
    """Put a backup into the database and the sandbox root that `config` names. The server must
    not be running. Both must be empty, unless `replace` says to overwrite what they hold.

    The files are copied next to their place first. Then the database changes over as a whole,
    and then the files are moved in. So a restore that fails on the way there, for want of
    space or because the backup is damaged, leaves everything as it was.
    """
    with _faults_explained():
        directory = directory.resolve()
        manifest = _read_manifest(directory)
        database = _database(config.database_url)
        if database.kind != manifest.store:
            raise BackupError(
                f"the backup is of a {manifest.store} database and database_url names a "
                f"{database.kind} one"
            )
        known = load_migrations(manifest.store)[-1].version
        if manifest.schema_version > known:
            raise BackupError(
                f"the backup has schema version {manifest.schema_version}, and this build of "
                f"Singletree knows versions up to {known}. Restore it with a newer build"
            )
        root = config.sandbox.root.resolve()
        database.require_free(replace=replace)
        if not replace and (held := sessions_in(root)):
            raise BackupError(
                f"{root} already holds the files of {len(held)} session(s). Restore to an empty "
                "sandbox.root, or add --replace to overwrite what is there"
            )
        if config.sandbox.driver == "docker":
            asyncio.run(_stop_containers(config.sandbox))
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".restoring-", dir=root))
        try:
            _stage_files(directory / _FILES, staging, manifest)
            database.load(directory / _DATABASE, manifest, replace=replace)
            replace_sessions(root, staging)
        finally:
            remove_tree(staging)
    return manifest


def describe(manifest: Manifest) -> str:
    """What the backup holds, for a person."""
    rows = ", ".join(f"{table} {count}" for table, count in manifest.tables.items())
    lines = [
        f"database: {manifest.store}, schema version {manifest.schema_version}",
        f"rows: {rows}",
        f"files: {manifest.files} ({manifest.file_bytes} bytes)",
    ]
    lines += [
        f"left out from {session_id}: {count} (special files, what the server may not read, "
        "directories nested too deep)"
        for session_id, count in manifest.left_out.items()
    ]
    if manifest.deleted_meanwhile:
        lines.append(
            "deleted while the backup was made, and not brought back by a restore: "
            + ", ".join(manifest.deleted_meanwhile)
        )
    return "\n".join(lines)


def _write(config: ServerConfig, database: Database, directory: Path) -> Manifest:
    (directory / _DATABASE).mkdir(mode=0o700)
    created_at = datetime.now(UTC)
    dump = database.dump(directory / _DATABASE)
    tallies = copy_sessions(config.sandbox.root.resolve(), directory / _FILES, dump.session_ids)
    # A deletion takes the row first and the files after it. Either tells of one that
    # happened meanwhile: the row is gone by now, or the files vanished during the copy.
    deleted = set(dump.session_ids) - database.session_ids()
    deleted.update(session_id for session_id, tally in tallies.items() if tally.deleted)
    copied = _total(tally for session_id, tally in tallies.items() if session_id not in deleted)
    manifest = Manifest(
        created_at=created_at,
        singletree=__version__,
        store=database.kind,
        schema_version=dump.schema_version,
        tables=dump.tables,
        files=copied.files,
        file_bytes=copied.size,
        left_out={
            session_id: tally.left_out
            for session_id, tally in tallies.items()
            if tally.left_out and session_id not in deleted
        },
        deleted_meanwhile=tuple(sorted(deleted)),
    )
    (directory / _MANIFEST).write_text(manifest.model_dump_json(indent=2) + "\n")
    return manifest


def _read_manifest(directory: Path) -> Manifest:
    path = directory / _MANIFEST
    if not path.is_file():
        raise BackupError(
            f"{directory} is not a finished backup: it has no {_MANIFEST}, which is written last"
        )
    try:
        return Manifest.model_validate_json(path.read_bytes())
    except ValidationError as error:
        raise BackupError(
            f"{path} cannot be read by Singletree {__version__}: {error.errors()[0]['msg']}"
        ) from error


def _stage_files(source: Path, staging: Path, manifest: Manifest) -> None:
    wanted = sessions_in(source) - set(manifest.deleted_meanwhile)
    copied = _total(copy_sessions(source, staging, sorted(wanted)).values())
    if copied.left_out or copied.files != manifest.files:
        raise BackupError(
            f"{source} is not whole: {copied.files} files could be read of the {manifest.files} "
            f"that {_MANIFEST} counts, and {copied.left_out} other entries could not"
        )


def _total(tallies: Iterable[Tally]) -> Tally:
    total = Tally()
    for tally in tallies:
        total.files += tally.files
        total.size += tally.size
        total.left_out += tally.left_out
    return total


def _database(url: str) -> Database:
    if url.startswith("sqlite:///"):
        return SqliteDatabase(Path(url.removeprefix("sqlite:///")))
    if url.startswith(("postgresql://", "postgres://")):
        return PostgresDatabase(url)
    raise BackupError(
        f"database_url names a {url.partition(':')[0]} store, which keeps nothing to back up "
        "or restore"
    )


async def _stop_containers(config: SandboxConfig) -> None:
    """A container that outlived a crashed server goes on seeing the directory it was started
    on, even deleted. Stopped, it is started again on the restored one."""
    await DockerSandboxProvider(config).stop_all()


@contextlib.contextmanager
def _faults_explained() -> Iterator[None]:
    """Turn what a full disk or an unreachable database raises into a message for the person
    who runs the command."""
    try:
        yield
    except (OSError, sqlite3.Error, asyncpg.PostgresError, asyncpg.InterfaceError) as error:
        raise BackupError(str(error) or type(error).__name__) from error

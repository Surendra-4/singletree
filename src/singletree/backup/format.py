"""What a backup says about itself, and what each kind of database does for one."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from singletree.events import Frozen
from singletree.protocols import SingletreeError

StoreKind = Literal["sqlite", "postgres"]


class BackupError(SingletreeError):
    """A backup or a restore cannot be done, and the message says why."""


class Manifest(Frozen):
    """The contents of backup.json."""

    created_at: datetime  # when the copy of the database was begun
    singletree: str  # the version of the build that made the backup
    store: StoreKind
    schema_version: int
    tables: dict[str, int]  # rows in each table of the database
    files: int  # regular files of sessions, recorded contents included
    file_bytes: int
    # Session id -> how many entries of its files are not in the backup: special files, what
    # the server's user cannot read, and what is nested too deep.
    left_out: dict[str, int]
    # Sessions whose deletion began between the copy of the database and the end of that of the
    # files. The database in the backup still has them; a restore does not bring them back.
    deleted_meanwhile: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Dump:
    """What a database wrote into a backup."""

    schema_version: int
    tables: dict[str, int]
    session_ids: list[str]


class Database(Protocol):
    """The database a `database_url` names. Every method blocks."""

    kind: StoreKind

    def dump(self, directory: Path) -> Dump:
        """Copy every table, as it is at one moment, into an empty directory. The server may
        be running."""
        ...

    def session_ids(self) -> set[str]:
        """The sessions there are now."""
        ...

    def require_free(self, *, replace: bool) -> None:
        """Raise BackupError unless a backup may be loaded: the database holds no data or may be
        replaced, and no server is using it."""
        ...

    def load(self, directory: Path, manifest: Manifest, *, replace: bool) -> None:
        """Put what `dump` wrote in place of what the database holds, bring it up to this
        build's schema and delete the sessions in `manifest.deleted_meanwhile`. It happens as
        a whole or not at all."""
        ...

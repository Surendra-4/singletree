"""Schema migrations: plain SQL files named `NNNN_name.sql`, one directory per backend.

A migration is applied once, in version order, inside the transaction that records it in
`schema_migrations`. Released files are history: change the schema by adding a file.

The version also speaks for what is stored as JSON, a session's config and the events. A change to
one of their models adds a file as well, so that an older build refuses the database
(`SchemaTooNew`) and does not fail on its rows. When no table changes the file holds a comment
that names the change and `SELECT 1;`, because PostgreSQL's driver needs a statement.

One migration is finished in Python, in the same transaction: `FOLDED_TENANTS` adds columns that
only Python's idea of case can fill.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from importlib import resources
from typing import Literal, NamedTuple

from singletree.protocols import SingletreeError

FOLDED_TENANTS = "tenants_folded"


class Migration(NamedTuple):
    version: int
    name: str
    sql: str


def load_migrations(backend: Literal["sqlite", "postgres"]) -> list[Migration]:
    """Read the backend's migrations from the installed package, oldest first."""
    migrations = []
    for entry in resources.files(__name__).joinpath(backend).iterdir():
        if entry.name.endswith(".sql"):
            version, _, name = entry.name.removesuffix(".sql").partition("_")
            migrations.append(Migration(int(version), name, entry.read_text(encoding="utf-8")))
    return sorted(migrations)


class SchemaTooNew(SingletreeError):
    """The database has migrations this build does not know, so a newer build has used it."""

    def __init__(self, found: int, known: int) -> None:
        super().__init__(
            f"the database has schema version {found}, and this build of Singletree knows "
            f"versions up to {known}: a newer build has used this database, and an older one "
            "could damage it. Start the newer build again, or go back to a backup made before "
            "the upgrade (singletree restore)."
        )


def outstanding(migrations: Sequence[Migration], applied: Collection[int]) -> list[Migration]:
    """Those of this build's migrations that a database with the versions `applied` still
    needs. Raises SchemaTooNew when it has one this build does not know."""
    if set(applied) - {migration.version for migration in migrations}:
        raise SchemaTooNew(max(applied), migrations[-1].version)
    return [migration for migration in migrations if migration.version not in applied]

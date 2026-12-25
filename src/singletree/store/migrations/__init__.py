"""Schema migrations: plain SQL files named `NNNN_name.sql`, one directory per backend.

A migration is applied once, in version order, inside the transaction that records it in
`schema_migrations`. Released files are history: change the schema by adding a file.
"""

from __future__ import annotations

from importlib import resources
from typing import Literal, NamedTuple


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

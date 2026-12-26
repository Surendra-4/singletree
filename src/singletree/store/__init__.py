"""Session stores. `open_store` picks one from a URL."""

from __future__ import annotations

from pathlib import Path

from singletree.metrics import Metrics
from singletree.protocols import EventStore
from singletree.store.memory import MemoryStore
from singletree.store.postgres import PostgresStore
from singletree.store.sqlite import SqliteStore


async def open_store(
    url: str, *, max_leased_per_tenant: int | None = None, metrics: Metrics | None = None
) -> EventStore:
    """`memory://`, `sqlite:///path/to/file.db` or `postgresql://user:pass@host/db`.

    The SQLite path is relative to the working directory; a fourth slash makes it absolute.
    `max_leased_per_tenant` is how many sessions of one tenant the store's `claim` lets
    workers hold at once; None is any number, which suits a process that claims nothing.
    Call `migrate()` on the result before using it.
    """
    if url.startswith("memory://"):
        return MemoryStore(max_leased_per_tenant=max_leased_per_tenant)
    if url.startswith("sqlite:///"):
        path = url.removeprefix("sqlite:///")
        if path in ("", ":memory:"):
            raise ValueError("a sqlite:/// URL needs a file path; use memory:// to keep nothing")
        return await SqliteStore.open(Path(path), max_leased_per_tenant=max_leased_per_tenant)
    if url.startswith(("postgresql://", "postgres://")):
        return await PostgresStore.open(
            url, max_leased_per_tenant=max_leased_per_tenant, metrics=metrics
        )
    # The URL can hold a password, so only its scheme is named.
    raise ValueError(f"no store for the URL scheme {url.partition(':')[0]!r}")

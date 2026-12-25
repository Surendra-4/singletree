"""Session stores. `open_store` picks one from a URL."""

from __future__ import annotations

from pathlib import Path

from singletree.protocols import EventStore
from singletree.store.memory import MemoryStore
from singletree.store.postgres import PostgresStore
from singletree.store.sqlite import SqliteStore


async def open_store(url: str) -> EventStore:
    """`memory://`, `sqlite:///path/to/file.db` or `postgresql://user:pass@host/db`.

    The SQLite path is relative to the working directory; a fourth slash makes it absolute.
    Call `migrate()` on the result before using it.
    """
    if url.startswith("memory://"):
        return MemoryStore()
    if url.startswith("sqlite:///"):
        path = url.removeprefix("sqlite:///")
        if path in ("", ":memory:"):
            raise ValueError("a sqlite:/// URL needs a file path; use memory:// to keep nothing")
        return await SqliteStore.open(Path(path))
    if url.startswith(("postgresql://", "postgres://")):
        return await PostgresStore.open(url)
    # The URL can hold a password, so only its scheme is named.
    raise ValueError(f"no store for the URL scheme {url.partition(':')[0]!r}")

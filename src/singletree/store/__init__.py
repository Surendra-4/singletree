"""Session stores. `open_store` picks one from a URL."""

from __future__ import annotations

from singletree.protocols import EventStore
from singletree.store.memory import MemoryStore


async def open_store(url: str) -> EventStore:
    """`memory://`, `sqlite:///path/to/file.db` or `postgresql://user:pass@host/db`."""
    if url.startswith("memory://"):
        return MemoryStore()
    raise NotImplementedError(f"no store for {url!r} yet")

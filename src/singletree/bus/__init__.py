"""Live fan-out. `open_bus` picks an implementation from the database URL."""

from __future__ import annotations

from singletree.bus.memory import MemoryBus
from singletree.bus.postgres import PostgresBus
from singletree.protocols import Bus


async def open_bus(database_url: str) -> Bus:
    """One process (memory or SQLite) uses asyncio queues; PostgreSQL uses LISTEN/NOTIFY.

    The PostgreSQL bus needs the store's migrations applied first.
    """
    if database_url.startswith(("memory://", "sqlite://")):
        return MemoryBus()
    if database_url.startswith(("postgresql://", "postgres://")):
        return await PostgresBus.open(database_url)
    # The URL can hold a password, so only its scheme is named.
    raise ValueError(f"no bus for the URL scheme {database_url.partition(':')[0]!r}")

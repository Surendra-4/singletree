"""Live fan-out. `open_bus` picks an implementation from the database URL."""

from __future__ import annotations

from singletree.bus.memory import MemoryBus
from singletree.protocols import Bus


async def open_bus(database_url: str) -> Bus:
    """One process (memory or SQLite) uses asyncio queues; PostgreSQL uses LISTEN/NOTIFY."""
    if database_url.startswith(("memory://", "sqlite://")):
        return MemoryBus()
    raise NotImplementedError(f"no bus for {database_url!r} yet")

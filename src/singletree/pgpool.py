"""The PostgreSQL connection pool as the store and the bus both hold it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine

import asyncpg

CONNECT_TIMEOUT_S = 10.0
ACQUIRE_TIMEOUT_S = 10.0
_CLOSE_TIMEOUT_S = 10.0

type _OnConnect = Callable[[asyncpg.Connection[asyncpg.Record]], Coroutine[None, None, None]]


async def _keep_session(_conn: asyncpg.Connection[asyncpg.Record]) -> None:
    """Stands in for the reset query asyncpg sends whenever a connection goes back to the pool,
    a round trip per operation. Neither user leaves anything on a pooled session to reset: no
    LISTEN, no session-level lock or setting, no cursor."""


async def open_pool(
    dsn: str, *, size: int, command_timeout_s: float, init: _OnConnect | None = None
) -> asyncpg.Pool[asyncpg.Record]:
    return await asyncpg.create_pool(
        dsn,
        min_size=1,
        max_size=size,
        timeout=CONNECT_TIMEOUT_S,
        command_timeout=command_timeout_s,
        init=init,
        reset=_keep_session,
    )


async def close_pool(pool: asyncpg.Pool[asyncpg.Record]) -> None:
    """Close the pool, and cut its connections if they are not released in time."""
    try:
        async with asyncio.timeout(_CLOSE_TIMEOUT_S):
            await pool.close()
    except TimeoutError:
        pool.terminate()

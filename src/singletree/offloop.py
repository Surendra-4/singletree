"""Work on a whole log, kept off the event loop.

Folding or serialising an event takes microseconds, and a log may hold tens of thousands of
events. Done on the event loop in one piece, that is a tenth of a second or more in which no
other request and no other session of the process moves.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

# Below this many events the work is done before a thread could have been handed it.
_INLINE_EVENTS = 256


async def off_loop[T](events: int, work: Callable[[], T]) -> T:
    """The result of `work`, which is pure and costs time in proportion to `events`. For more
    than a few events it runs on a worker thread, and the event loop goes on meanwhile."""
    if events <= _INLINE_EVENTS:
        return work()
    return await asyncio.to_thread(work)

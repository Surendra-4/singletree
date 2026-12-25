"""The subscriber queues of one process. Every bus delivers to its local readers through this."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

from singletree.events import BusItem

_QUEUE_SIZE = 1024  # a reader this far behind is dropped and must re-read the log

type _Queue = asyncio.Queue[BusItem | None]  # None ends the reader's iterator


def _end(queue: _Queue) -> None:
    """Stop the reader once it has taken what is already queued."""
    if queue.full():
        queue.get_nowait()
    queue.put_nowait(None)


class Fanout:
    def __init__(self) -> None:
        self._queues: dict[str, set[_Queue]] = {}

    def session_ids(self) -> list[str]:
        """Sessions that have a reader in this process."""
        return list(self._queues)

    def deliver(self, session_id: str, item: BusItem) -> None:
        for queue in list(self._queues.get(session_id, ())):
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                self._remove(session_id, queue)
                _end(queue)

    @contextlib.asynccontextmanager
    async def subscribe(self, session_id: str) -> AsyncIterator[AsyncIterator[BusItem]]:
        queue: _Queue = asyncio.Queue(maxsize=_QUEUE_SIZE)
        self._queues.setdefault(session_id, set()).add(queue)

        async def items() -> AsyncIterator[BusItem]:
            while (item := await queue.get()) is not None:
                yield item

        try:
            yield items()
        finally:
            self._remove(session_id, queue)

    def close(self) -> None:
        """End every reader's iterator."""
        queues, self._queues = self._queues, {}
        for session_queues in queues.values():
            for queue in session_queues:
                _end(queue)

    def _remove(self, session_id: str, queue: _Queue) -> None:
        queues = self._queues.get(session_id)
        if queues is not None:
            queues.discard(queue)
            if not queues:
                del self._queues[session_id]

"""In-process Bus: asyncio queues. Used by single-process deployments and tests."""

from __future__ import annotations

import asyncio
import contextlib
from collections import defaultdict
from collections.abc import AsyncIterator, Sequence

from singletree.events import BusItem, Delta

_QUEUE_SIZE = 1024  # a reader this far behind is dropped and must re-read the log


class MemoryBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[BusItem | None]]] = defaultdict(set)
        self._inflight: dict[str, dict[tuple[str, str], list[str]]] = defaultdict(dict)
        self._work = asyncio.Event()

    async def publish(self, session_id: str, item: BusItem) -> None:
        if isinstance(item, Delta):
            calls = self._inflight[session_id]
            if item.kind == "status" and item.text == "done":
                for key in [k for k in calls if k[0] == item.call_id]:
                    del calls[key]
            elif item.kind in ("text", "reasoning"):
                calls.setdefault((item.call_id, item.kind), []).append(item.text)
        for queue in list(self._subscribers.get(session_id, ())):
            try:
                queue.put_nowait(item)
            except asyncio.QueueFull:
                self._subscribers[session_id].discard(queue)
                with contextlib.suppress(asyncio.QueueFull):
                    queue.get_nowait()
                    queue.put_nowait(None)

    @contextlib.asynccontextmanager
    async def subscribe(self, session_id: str) -> AsyncIterator[AsyncIterator[BusItem]]:
        queue: asyncio.Queue[BusItem | None] = asyncio.Queue(maxsize=_QUEUE_SIZE)
        self._subscribers[session_id].add(queue)

        async def items() -> AsyncIterator[BusItem]:
            while (item := await queue.get()) is not None:
                yield item

        try:
            yield items()
        finally:
            self._subscribers[session_id].discard(queue)
            if not self._subscribers[session_id]:
                del self._subscribers[session_id]

    async def inflight(self, session_id: str) -> Sequence[Delta]:
        return [
            Delta(kind=kind, call_id=call_id, text="".join(parts))
            for (call_id, kind), parts in self._inflight.get(session_id, {}).items()
        ]

    async def notify_work(self) -> None:
        self._work.set()

    async def wait_work(self, timeout_s: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._work.wait(), timeout_s)
        self._work.clear()

    async def close(self) -> None:
        for queues in self._subscribers.values():
            for queue in queues:
                with contextlib.suppress(asyncio.QueueFull):
                    queue.put_nowait(None)

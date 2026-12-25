"""In-process Bus: asyncio queues. Used by single-process deployments and tests."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager

from singletree.bus.fanout import Fanout
from singletree.events import BusItem, Delta


class MemoryBus:
    def __init__(self) -> None:
        self._fanout = Fanout()
        # session id -> call id -> kind -> the pieces of text streamed so far
        self._inflight: dict[str, dict[str, dict[str, list[str]]]] = {}
        self._work = asyncio.Event()

    async def publish(self, session_id: str, item: BusItem) -> None:
        if isinstance(item, Delta):
            calls = self._inflight.setdefault(session_id, {})
            if item.kind != "status":
                calls.setdefault(item.call_id, {}).setdefault(item.kind, []).append(item.text)
            elif item.text == "done":
                calls.pop(item.call_id, None)
            if not calls:
                del self._inflight[session_id]
        self._fanout.deliver(session_id, item)

    def subscribe(self, session_id: str) -> AbstractAsyncContextManager[AsyncIterator[BusItem]]:
        return self._fanout.subscribe(session_id)

    async def inflight(self, session_id: str) -> Sequence[Delta]:
        return [
            Delta(kind=kind, call_id=call_id, text="".join(parts))
            for call_id, kinds in self._inflight.get(session_id, {}).items()
            for kind, parts in kinds.items()
        ]

    async def notify_work(self) -> None:
        self._work.set()

    async def wait_work(self, timeout_s: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._work.wait(), timeout_s)
        self._work.clear()

    async def close(self) -> None:
        self._fanout.close()

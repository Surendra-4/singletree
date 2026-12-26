"""In-process Bus: asyncio queues. Used by single-process deployments and tests."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field

from singletree.bus.fanout import Fanout
from singletree.events import WAITING, BusItem, Delta


@dataclass(slots=True)
class _Call:
    """Where a model call in progress stands."""

    waiting: Delta | None = None  # its status, while it waits
    parts: dict[str, list[str]] = field(default_factory=dict)  # kind -> text streamed so far


class MemoryBus:
    def __init__(self) -> None:
        self._fanout = Fanout()
        self._inflight: dict[str, dict[str, _Call]] = {}  # session id -> call id -> the call
        self._work = asyncio.Event()

    async def publish(self, session_id: str, item: BusItem) -> None:
        if isinstance(item, Delta):
            self._note(session_id, item)
        self._fanout.deliver(session_id, item)

    def subscribe(self, session_id: str) -> AbstractAsyncContextManager[AsyncIterator[BusItem]]:
        return self._fanout.subscribe(session_id)

    async def inflight(self, session_id: str) -> Sequence[Delta]:
        deltas: list[Delta] = []
        for call_id, call in self._inflight.get(session_id, {}).items():
            if call.waiting is not None:
                deltas.append(call.waiting)
            deltas += [
                Delta(kind=kind, call_id=call_id, text="".join(parts))
                for kind, parts in call.parts.items()
            ]
        return deltas

    async def notify_work(self) -> None:
        self._work.set()

    async def wait_work(self, timeout_s: float) -> None:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._work.wait(), timeout_s)
        self._work.clear()

    async def close(self) -> None:
        self._fanout.close()

    def _note(self, session_id: str, delta: Delta) -> None:
        """Keep what a reader that joins late has to be told about the call."""
        calls = self._inflight.setdefault(session_id, {})
        if delta.kind != "status":
            parts = calls.setdefault(delta.call_id, _Call()).parts
            parts.setdefault(delta.kind, []).append(delta.text)
        elif delta.text in WAITING:
            calls.setdefault(delta.call_id, _Call()).waiting = delta
        elif delta.text == "done":
            calls.pop(delta.call_id, None)
        elif (call := calls.get(delta.call_id)) is not None:
            call.waiting = None
            if not call.parts:  # nothing to tell until it streams, which it may never do
                del calls[delta.call_id]
        if not calls:
            del self._inflight[session_id]

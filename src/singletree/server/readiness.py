"""Whether the parts a server needs answer right now: the store, the sandbox driver and every
model server. The MCP servers are reported with them, though the server can do without.

Each is asked at most once every few seconds, however many ask about it, and is given up on
after a short wait. So neither a crowd of monitors nor a part that hangs costs more than that.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from functools import partial

from singletree.runtime import Runtime

logger = logging.getLogger(__name__)

_FRESH_S = 5.0  # how long an answer is good for
_PATIENCE_S = 2.0  # monitors give up after a few seconds themselves


class Readiness:
    def __init__(
        self, runtime: Runtime, *, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        self._runtime = runtime
        asks: dict[str, Callable[[], Awaitable[object]]] = {
            "store": lambda: runtime.store.get_tenant("readiness-probe"),
            "sandbox": self._count_sandboxes,
        }
        for name in runtime.models.names():
            asks[f"model:{name}"] = runtime.models.get(name)[1].check
        for name in runtime.mcp.names():
            asks[f"mcp:{name}"] = partial(runtime.mcp.check, name)
        self._checks = [_Check(name, ask, monotonic) for name, ask in asks.items()]

    async def checks(self) -> dict[str, bool]:
        """Each part by name and whether it answers. The metrics are brought up to date too."""
        answers = await asyncio.gather(*(check.answers() for check in self._checks))
        found = {check.name: ok for check, ok in zip(self._checks, answers, strict=True)}
        for name, ok in found.items():
            self._runtime.metrics.ready.labels(name).set(ok)
        return found

    def enough(self, found: Mapping[str, bool]) -> bool:
        """Whether the server can do its work with the parts that were found to answer. It can
        do without a model server for as long as a fallback of that endpoint answers, which is
        where its runs then turn. It can always do without an MCP server, whose tools are then
        not offered."""
        models = self._runtime.models.names()
        others = (ok for check, ok in found.items() if not check.startswith(("model:", "mcp:")))
        return all(others) and all(self._is_served(name, found) for name in models)

    def _is_served(self, name: str, found: Mapping[str, bool]) -> bool:
        if found[f"model:{name}"]:
            return True
        fallback = self._runtime.models.get(name)[0].fallback
        return fallback is not None and self._is_served(fallback, found)

    async def _count_sandboxes(self) -> None:
        """The driver's count comes from what runs the sandboxes, so having it is the check."""
        self._runtime.metrics.sandboxes_running.set(await self._runtime.sandboxes.running())


class _Check:
    def __init__(
        self, name: str, ask: Callable[[], Awaitable[object]], monotonic: Callable[[], float]
    ) -> None:
        self.name = name
        self._ask = ask
        self._monotonic = monotonic
        self._asking = asyncio.Lock()  # those who come while the part is asked share the answer
        self._answered = True
        self._stale_at = float("-inf")

    async def answers(self) -> bool:
        async with self._asking:
            if self._monotonic() >= self._stale_at:
                error = await self._failure()
                self._report(error)
                self._answered = error is None
                self._stale_at = self._monotonic() + _FRESH_S
            return self._answered

    async def _failure(self) -> BaseException | None:
        task = asyncio.ensure_future(self._ask())
        try:
            await asyncio.wait({task}, timeout=_PATIENCE_S)
            return task.exception() if task.done() else TimeoutError("no answer in time")
        finally:
            # Not awaited: what a stuck part takes to let go must not hold up the answer.
            task.cancel()

    def _report(self, error: BaseException | None) -> None:
        """Log the change and not the state, which a monitor asks for every few seconds."""
        if error is not None and self._answered:
            logger.warning(
                "a part of the server does not answer", extra={"check": self.name}, exc_info=error
            )
        elif error is None and not self._answered:
            logger.info("a part of the server answers again", extra={"check": self.name})

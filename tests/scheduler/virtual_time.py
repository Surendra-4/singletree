"""Virtual time for asyncio tests: a timer fires as soon as nothing else can run, and the
loop's clock then reads the time the timer was set for. Hours of leases, heartbeats and
service times pass in microseconds, in the same order on every run."""

from __future__ import annotations

import asyncio
import functools
import selectors
from collections.abc import Callable, Coroutine

_MAX_TURNS_WITHOUT_PROGRESS = 100_000


class _SkippingSelector(selectors.DefaultSelector):
    """Moves the clock to the next timer where a real selector would sleep until it is due.

    A test that could never finish fails instead of hanging: when every task is blocked and
    no timer is pending, and when tasks keep running without the clock ever moving.
    """

    def __init__(self) -> None:
        super().__init__()
        self.now = 0.0
        self._turns_without_progress = 0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if ready:
            return ready
        if timeout is None:
            raise RuntimeError("deadlock: every task is waiting and no timer is pending")
        if timeout > 0:
            self.now += timeout
            self._turns_without_progress = 0
        else:
            self._turns_without_progress += 1
            if self._turns_without_progress > _MAX_TURNS_WITHOUT_PROGRESS:
                self._turns_without_progress = 0  # lets the loop shut down after the error
                raise RuntimeError("livelock: tasks keep running but the clock does not move")
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self._virtual = _SkippingSelector()
        super().__init__(self._virtual)

    def time(self) -> float:
        return self._virtual.now


def virtual_time[**P](test: Callable[P, Coroutine[object, object, None]]) -> Callable[P, None]:
    """Run an async test on a VirtualLoop. Its clock is `asyncio.get_running_loop().time`."""

    @functools.wraps(test)
    def run(*args: P.args, **kwargs: P.kwargs) -> None:
        asyncio.run(test(*args, **kwargs), loop_factory=VirtualLoop)

    return run


async def settle() -> None:
    """Return once every other task is blocked. The timer cannot fire while anything is
    runnable, because the clock only moves when the loop has nothing to do."""
    await asyncio.sleep(1e-6)

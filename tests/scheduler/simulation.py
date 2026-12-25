"""Two workloads on four slots in virtual time, each run through SlotScheduler and through
the obvious alternative: first come first served, any free slot.

`uv run python -m tests.scheduler.simulation` prints the numbers quoted in the README.
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import random
from collections import defaultdict
from collections.abc import AsyncIterator, Callable
from statistics import fmean
from typing import NamedTuple

from pydantic import JsonValue

from singletree.config import EndpointConfig
from singletree.protocols import Capabilities, InferenceScheduler, SlotLease
from singletree.scheduler import SlotScheduler
from singletree.testing import NullModelClient, StaticModels

from .virtual_time import VirtualLoop

SLOTS = 4
SERVICE_S = 2.0
AFFINITY_CALLS = 200
AFFINITY_SEEDS = range(40)
AFFINITY_PAUSES_S = ((0.0, 0.0), (10.0, 40.0), (30.0, 90.0), (60.0, 180.0))

MakeScheduler = Callable[[random.Random], InferenceScheduler]


class NaiveScheduler:
    """The baseline: one queue for everybody, and a random free slot for whoever is next."""

    def __init__(self, rng: random.Random) -> None:
        self._queue = asyncio.Semaphore(SLOTS)  # wakes waiters in arrival order
        self._free = list(range(SLOTS))
        self._rng = rng

    @contextlib.asynccontextmanager
    async def lease(
        self, *, endpoint: str, session_id: str, tenant_id: str
    ) -> AsyncIterator[SlotLease]:
        clock = asyncio.get_running_loop().time
        queued_at = clock()
        async with self._queue:
            slot = self._free.pop(self._rng.randrange(len(self._free)))
            try:
                yield SlotLease(
                    endpoint=endpoint, slot_id=slot, queue_ms=(clock() - queued_at) * 1000
                )
            finally:
                self._free.append(slot)

    def stats(self) -> dict[str, JsonValue]:
        return {}

    async def close(self) -> None:
        return None


def naive(rng: random.Random) -> InferenceScheduler:
    return NaiveScheduler(rng)


def singletree(rng: random.Random) -> InferenceScheduler:
    endpoint = EndpointConfig(name="default", base_url="http://unused", model="m", slots=SLOTS)
    client = NullModelClient(Capabilities(slot_pinning=True))
    return SlotScheduler(
        [endpoint],
        StaticModels({"default": (endpoint, client)}),
        max_queue=1000,
        monotonic=asyncio.get_running_loop().time,
    )


def flood_waits(make: MakeScheduler) -> dict[str, list[float]]:
    """Tenant A submits 40 calls at t=0, tenants B to F one call each at t=1 s.
    Returns every call's wait for a slot in seconds, per tenant."""

    async def scenario() -> dict[str, list[float]]:
        scheduler = make(random.Random(0))
        waits: dict[str, list[float]] = defaultdict(list)

        async def call(tenant: str, number: int) -> None:
            async with scheduler.lease(
                endpoint="default", session_id=f"{tenant}{number}", tenant_id=tenant
            ) as lease:
                waits[tenant].append(lease.queue_ms / 1000)
                await asyncio.sleep(SERVICE_S)

        async with asyncio.TaskGroup() as calls:
            for number in range(40):
                calls.create_task(call("A", number))
            await asyncio.sleep(1)
            for tenant in "BCDEF":
                calls.create_task(call(tenant, 0))
        return dict(waits)

    return asyncio.run(scenario(), loop_factory=VirtualLoop)


class Affinity(NamedTuple):
    hit_rate: float  # share of calls that ran on a slot still caching their session's prompt
    busy: float  # share of slot time spent serving calls


def affinity(make: MakeScheduler, seed: int, pause_s: tuple[float, float]) -> Affinity:
    """12 sessions of 3 tenants take turns on the slots until 200 calls were made.

    A session works like an agent does: a turn of 3 to 8 model calls with 0.2 to 1 s of tool
    time between them, then a pause drawn from `pause_s` until its user writes again. Short
    pauses mean more sessions in a turn at once, so busier slots.
    """

    async def scenario() -> Affinity:
        rng = random.Random(seed)
        scheduler = make(rng)
        clock = asyncio.get_running_loop().time
        cached: dict[int | None, str] = {}  # slot -> the session that ran on it last
        calls = hits = 0

        async def session(tenant: str, session_id: str) -> None:
            nonlocal calls, hits
            await asyncio.sleep(rng.uniform(0, pause_s[1]))
            while True:
                for _ in range(rng.randint(3, 8)):
                    if calls == AFFINITY_CALLS:
                        return
                    calls += 1
                    async with scheduler.lease(
                        endpoint="default", session_id=session_id, tenant_id=tenant
                    ) as lease:
                        hits += cached.get(lease.slot_id) == session_id
                        await asyncio.sleep(SERVICE_S)
                        cached[lease.slot_id] = session_id
                    await asyncio.sleep(rng.uniform(0.2, 1.0))
                await asyncio.sleep(rng.uniform(*pause_s))

        async with asyncio.TaskGroup() as sessions:
            for number in range(12):
                sessions.create_task(session(f"tenant{number % 3}", f"session{number}"))
        return Affinity(hits / calls, calls * SERVICE_S / (clock() * SLOTS))

    return asyncio.run(scenario(), loop_factory=VirtualLoop)


def percentile(values: list[float], percent: float) -> float:
    """Nearest rank: the smallest value with at least `percent` of the values at or below."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(percent / 100 * len(ordered)) - 1)]


def main() -> None:
    print(f"Wait for a slot in seconds: {SLOTS} slots, {SERVICE_S:.0f} s per call.")
    print("Tenant A floods 40 calls at t=0; B to F submit one call each at t=1 s.\n")
    print("tenant  calls  FIFO p50 / p95 / max    Singletree p50 / p95 / max")
    fifo, fair = flood_waits(naive), flood_waits(singletree)
    for tenant in sorted(fifo):
        columns = [
            " / ".join(f"{percentile(waits[tenant], p):4.1f}" for p in (50, 95, 100))
            for waits in (fifo, fair)
        ]
        print(f"{tenant:<6}  {len(fifo[tenant]):>5}  {columns[0]:<24}{columns[1]}")

    print(
        f"\nShare of calls that ran on a slot still caching their session: 12 sessions of "
        f"3 tenants, {AFFINITY_CALLS} calls, mean of {len(AFFINITY_SEEDS)} seeds.\n"
    )
    print("user pause  slots busy  any free slot  Singletree")
    for pause_s in AFFINITY_PAUSES_S:
        runs = {
            make: [affinity(make, seed, pause_s) for seed in AFFINITY_SEEDS]
            for make in (naive, singletree)
        }
        busy = fmean(run.busy for run in runs[singletree])
        rates = [fmean(run.hit_rate for run in runs[make]) for make in (naive, singletree)]
        pause = f"{pause_s[0]:.0f}-{pause_s[1]:.0f} s"
        print(f"{pause:<10}  {busy:>10.0%}  {rates[0]:>13.0%}  {rates[1]:>10.0%}")


if __name__ == "__main__":
    main()

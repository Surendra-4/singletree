"""Fair, cache-aware admission to the slots of local model servers.

A llama.cpp server decodes a fixed number of requests at once and keeps one prompt cache per
slot. So under load someone has to wait, and it must not always be the same tenant; and a
session that gets back the slot it used last skips re-reading its whole prompt, so which free
slot a call gets matters as much as when it gets one.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from statistics import fmean
from typing import NamedTuple

from pydantic import JsonValue

from singletree.config import EndpointConfig
from singletree.protocols import (
    ModelClient,
    ModelError,
    ModelRegistry,
    NotFound,
    QueueFull,
    QueueNotice,
    SlotLease,
)

_log = logging.getLogger(__name__)

_DEFAULT_SLOTS = 4  # when neither the configuration nor the server gives a count
_SERVICE_SAMPLES = 32  # finished leases the retry hint averages over
_ASSUMED_SERVICE_S = 10.0  # service time for the retry hint until a lease has finished


@dataclass(frozen=True, slots=True)
class _Holder:
    session_id: str
    tenant_id: str
    granted_at: float


@dataclass(slots=True)
class _Slot:
    holder: _Holder | None = None
    cached_session: str | None = None  # whose prompt the server's cache for this slot holds
    released_tick: int = 0  # orders slots by last use; 0 is never used


class _Grant(NamedTuple):
    slot: int
    affinity: bool  # the slot's cache holds this session's prompt


@dataclass(eq=False, slots=True)
class _Waiter:
    session_id: str
    tenant_id: str
    queued_at: float
    granted: asyncio.Future[_Grant]


class _Pool:
    """The slots of one endpoint and the calls queued for them.

    Apart from the two waits (`open` and a queued `acquire`), every method runs without
    suspending, so on one event loop the bookkeeping is atomic and needs no lock.
    """

    def __init__(
        self, configured_slots: int | None, *, max_queue: int, monotonic: Callable[[], float]
    ) -> None:
        self._configured_slots = configured_slots
        self._max_queue = max_queue
        self._monotonic = monotonic
        self._opening = asyncio.Lock()
        self._slots: list[_Slot] = []
        self.pins_slots = False
        self._queues: dict[str, deque[_Waiter]] = {}  # tenant -> its waiters, oldest first
        self._running: dict[str, int] = {}  # tenant -> leases it holds now
        self._served_tick: dict[str, int] = {}  # tenant -> when it last got a slot
        self._tick = 0  # one logical clock orders grants and releases, immune to clock ties
        self._service_s: deque[float] = deque(maxlen=_SERVICE_SAMPLES)
        self._granted = 0
        self._affinity_hits = 0
        self._wait_ms_total = 0.0
        self._wait_ms_max = 0.0

    @property
    def opened(self) -> bool:
        return bool(self._slots)

    async def open(self, client: ModelClient) -> None:
        """Size the pool: the configured count, else what the server reports, else a default.

        Runs on the first lease, not at construction, so starting the harness does not depend
        on the model server being up. A failed or cancelled probe leaves the pool unopened and
        the next lease probes again.
        """
        async with self._opening:
            if self._slots:
                return
            capabilities = await client.capabilities()
            count = self._configured_slots or capabilities.slots or _DEFAULT_SLOTS
            if capabilities.slots is not None and count > capabilities.slots:
                # llama.cpp wraps a slot id past its last slot onto an earlier one, so two of
                # our slots would share one of the server's and evict each other's cache.
                _log.warning(
                    "configured slots exceed what the server has; using the server's count",
                    extra={"configured": count, "server": capabilities.slots},
                )
                count = capabilities.slots
            self.pins_slots = capabilities.slot_pinning
            self._slots = [_Slot() for _ in range(count)]

    async def acquire(
        self, session_id: str, tenant_id: str, on_queued: QueueNotice | None = None
    ) -> tuple[int, float]:
        """Return a slot index and the milliseconds spent queued for it.

        A call that has to queue says so through `on_queued`, with the number of calls that
        were waiting before it: the queue has that number at hand. Where the call stands
        after that changes with every grant, and nobody is told."""
        if self._has_free_slot():
            # Dispatch runs whenever a slot frees, so a free slot means nobody is waiting.
            grant, wait_ms = self._grant(session_id, tenant_id), 0.0
        else:
            waiting = sum(self._waiting().values())
            if waiting >= self._max_queue:
                raise QueueFull(self._retry_after_s(waiting))
            waiter = _Waiter(
                session_id,
                tenant_id,
                self._monotonic(),
                asyncio.get_running_loop().create_future(),
            )
            self._queues.setdefault(tenant_id, deque()).append(waiter)
            try:
                if on_queued is not None:
                    await on_queued(waiting)
                grant = await waiter.granted
            except BaseException:  # cancelled, or something failed: this call will not run
                granted = waiter.granted
                if granted.done() and not granted.cancelled() and granted.exception() is None:
                    # Granted before the call could take it, at the latest in the turn of
                    # the loop that cancelled it: pass the slot on.
                    self._vacate(granted.result().slot)
                else:
                    self._forget(waiter)
                raise
            wait_ms = (self._monotonic() - waiter.queued_at) * 1000
        self._granted += 1
        self._affinity_hits += grant.affinity
        self._wait_ms_total += wait_ms
        self._wait_ms_max = max(self._wait_ms_max, wait_ms)
        return grant.slot, wait_ms

    def release(self, index: int) -> None:
        """Give back a slot whose lease ran: its cache now belongs to the lease's session."""
        slot = self._slots[index]
        assert slot.holder is not None
        self._tick += 1
        slot.cached_session, slot.released_tick = slot.holder.session_id, self._tick
        self._service_s.append(self._monotonic() - slot.holder.granted_at)
        self._vacate(index)

    def fail_waiting(self, fault: ModelError) -> None:
        """Fail every queued call with this fault. Like a cancelled one, such a call no longer
        counts from now on, and leaves the queue when its task next runs."""
        for queue in self._queues.values():
            for waiter in queue:
                if not waiter.granted.done():
                    waiter.granted.set_exception(
                        ModelError(fault.kind, str(fault), retryable=fault.retryable)
                    )

    def stats(self) -> dict[str, JsonValue]:
        """Tenants are counted and never named: these numbers are served as metrics, to
        whoever can reach the port."""
        waiting = self._waiting()
        return {
            "slots": len(self._slots) or self._configured_slots,  # None until the first lease
            "running": sum(self._running.values()),
            "waiting": sum(waiting.values()),
            "tenants_running": len(self._running),
            "tenants_waiting": len(waiting),
            "max_running_per_tenant": max(self._running.values(), default=0),
            "max_waiting_per_tenant": max(waiting.values(), default=0),
            "leases_granted": self._granted,
            "affinity_hits": self._affinity_hits,
            "queue_wait_ms_total": self._wait_ms_total,
            "queue_wait_ms_max": self._wait_ms_max,
        }

    def _has_free_slot(self) -> bool:
        return any(slot.holder is None for slot in self._slots)

    def _waiting(self) -> dict[str, int]:
        """Live waiters per tenant. A cancelled or failed waiter stays queued until its task
        next runs, so it is filtered out here instead of being counted until then."""
        counts = {
            tenant_id: sum(not waiter.granted.done() for waiter in queue)
            for tenant_id, queue in self._queues.items()
        }
        return {tenant_id: count for tenant_id, count in counts.items() if count}

    def _retry_after_s(self, waiting: int) -> float:
        """About when a call arriving now would get a slot: every call ahead of it, and the
        call itself, needs one grant, and a slot frees every `service time / slots` seconds."""
        service_s = fmean(self._service_s) if self._service_s else _ASSUMED_SERVICE_S
        return service_s * (waiting + 1) / len(self._slots)

    def _grant(self, session_id: str, tenant_id: str) -> _Grant:
        """Lease a free slot: the one caching this session, else the least recently used."""
        free = [index for index, slot in enumerate(self._slots) if slot.holder is None]
        cached = [index for index in free if self._slots[index].cached_session == session_id]
        index = cached[0] if cached else min(free, key=lambda i: self._slots[i].released_tick)
        self._slots[index].holder = _Holder(session_id, tenant_id, self._monotonic())
        self._running[tenant_id] = self._running.get(tenant_id, 0) + 1
        self._tick += 1
        self._served_tick[tenant_id] = self._tick
        return _Grant(index, bool(cached))

    def _vacate(self, index: int) -> None:
        slot = self._slots[index]
        assert slot.holder is not None
        tenant_id = slot.holder.tenant_id
        slot.holder = None
        if self._running[tenant_id] == 1:
            del self._running[tenant_id]
        else:
            self._running[tenant_id] -= 1
        self._dispatch()

    def _dispatch(self) -> None:
        """Hand free slots to waiters: the tenant with the fewest running calls first, among
        equals the one served longest ago, and within a tenant its oldest waiter."""
        while self._queues and self._has_free_slot():
            tenant_id = min(
                self._queues,
                key=lambda t: (self._running.get(t, 0), self._served_tick.get(t, 0)),
            )
            queue = self._queues[tenant_id]
            waiter = queue.popleft()
            if not queue:
                del self._queues[tenant_id]
            if not waiter.granted.done():  # else cancelled or failed, and yet to clean up
                waiter.granted.set_result(self._grant(waiter.session_id, tenant_id))

    def _forget(self, waiter: _Waiter) -> None:
        queue = self._queues.get(waiter.tenant_id)
        if queue is not None and waiter in queue:
            queue.remove(waiter)
            if not queue:
                del self._queues[waiter.tenant_id]


class SlotScheduler:
    """Shares each endpoint's inference slots among tenants. See `_Pool` for the policy."""

    def __init__(
        self,
        endpoints: Sequence[EndpointConfig],
        models: ModelRegistry,
        *,
        max_queue: int,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._models = models
        self._pools = {
            endpoint.name: _Pool(endpoint.slots, max_queue=max_queue, monotonic=monotonic)
            for endpoint in endpoints
        }

    @contextlib.asynccontextmanager
    async def lease(
        self,
        *,
        endpoint: str,
        session_id: str,
        tenant_id: str,
        on_queued: QueueNotice | None = None,
    ) -> AsyncIterator[SlotLease]:
        pool = self._pools.get(endpoint)
        if pool is None:
            raise NotFound(f"endpoint {endpoint}")
        if not pool.opened:
            _, client = self._models.get(endpoint)
            await pool.open(client)
        slot, queue_ms = await pool.acquire(session_id, tenant_id, on_queued)
        try:
            yield SlotLease(slot_id=slot if pool.pins_slots else None, queue_ms=queue_ms)
        except ModelError as fault:
            if fault.hung:  # a slot is of no use to the calls that wait for one
                pool.fail_waiting(fault)
            raise
        finally:
            pool.release(slot)

    def stats(self) -> dict[str, JsonValue]:
        """Per endpoint: slots, running and waiting calls, how many tenants those belong to and
        the most that one tenant has, and totals."""
        return {name: pool.stats() for name, pool in self._pools.items()}

"""SlotScheduler: slot counts, fairness across tenants, cache affinity, overload, cancellation."""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from singletree.config import EndpointConfig
from singletree.metrics import Metrics
from singletree.protocols import Capabilities, ModelError, NotFound, QueueFull, SlotLease
from singletree.scheduler.slots import SlotScheduler
from singletree.testing import NullModelClient, StaticModels

from .virtual_time import settle, virtual_time


def endpoint(name: str = "default", *, slots: int | None = None) -> EndpointConfig:
    return EndpointConfig(name=name, base_url="http://unused", model="test", slots=slots)


def make_scheduler(
    *,
    slots: int | None = 2,
    reported: int | None = None,
    pinning: bool = True,
    max_queue: int = 1000,
) -> SlotScheduler:
    config = endpoint(slots=slots)
    client = NullModelClient(Capabilities(slots=reported, slot_pinning=pinning))
    return SlotScheduler(
        [config],
        StaticModels({"default": (config, client)}),
        max_queue=max_queue,
        monotonic=asyncio.get_running_loop().time,
    )


def load(scheduler: SlotScheduler) -> tuple[object, object]:
    stats = scheduler.stats()["default"]
    assert isinstance(stats, dict)
    return stats["running"], stats["waiting"]


def tenant_load(scheduler: SlotScheduler) -> dict[str, object]:
    """What the stats say about tenants: how many have calls, and the most one of them has."""
    stats = scheduler.stats()["default"]
    assert isinstance(stats, dict)
    return {name: value for name, value in stats.items() if "tenant" in name}


def spread(tenants: list[str]) -> tuple[int, int]:
    """How many tenants a list of calls belongs to, and the most calls one of them has."""
    return len(set(tenants)), max((tenants.count(tenant) for tenant in tenants), default=0)


class Calls:
    """Starts model calls against one scheduler and records the lease each one got."""

    def __init__(self, scheduler: SlotScheduler) -> None:
        self._scheduler = scheduler
        self.leases: dict[str, SlotLease] = {}  # in the order they were granted
        self.tasks: dict[str, asyncio.Task[None]] = {}

    def start(
        self,
        name: str,
        *,
        tenant: str = "t1",
        session: str | None = None,
        service_s: float = 2.0,
        fault: Exception | None = None,
    ) -> asyncio.Task[None]:
        """`fault` is what the call ends with, for one that fails."""
        call = self._call(name, tenant, session or name, service_s, fault)
        self.tasks[name] = asyncio.create_task(call)
        return self.tasks[name]

    async def _call(
        self, name: str, tenant: str, session: str, service_s: float, fault: Exception | None
    ) -> None:
        async with self._scheduler.lease(
            endpoint="default", session_id=session, tenant_id=tenant
        ) as lease:
            self.leases[name] = lease
            await asyncio.sleep(service_s)
            if fault is not None:
                raise fault

    @property
    def order(self) -> list[str]:
        return list(self.leases)

    def slot(self, name: str) -> int | None:
        return self.leases[name].slot_id

    async def finish(self) -> None:
        await asyncio.wait(self.tasks.values())
        for task in self.tasks.values():
            if not task.cancelled():
                task.result()


# ---------------------------------------------------------------------------- slot count


@pytest.mark.parametrize(
    ("configured", "reported", "expected"),
    [(3, 8, 3), (None, 8, 8), (None, None, 4), (8, 3, 3)],
)
@virtual_time
async def test_slot_count_is_configured_else_reported_else_four(
    configured: int | None, reported: int | None, expected: int
) -> None:
    scheduler = make_scheduler(slots=configured, reported=reported)
    calls = Calls(scheduler)
    for n in range(expected + 1):
        calls.start(f"c{n}")
    await settle()

    assert scheduler.stats()["default"]["slots"] == expected
    assert load(scheduler) == (expected, 1)
    await calls.finish()


class ProbedClient(NullModelClient):
    """A model client whose capability probe takes time and can fail."""

    def __init__(self, capabilities: Capabilities, *, failures: int = 0) -> None:
        super().__init__(capabilities)
        self.probes = 0
        self._failures = failures

    async def capabilities(self) -> Capabilities:
        self.probes += 1
        await asyncio.sleep(0.5)
        if self._failures:
            self._failures -= 1
            raise ConnectionError("the model server is down")
        return await super().capabilities()


def probed_scheduler(client: ProbedClient) -> SlotScheduler:
    config = endpoint()
    return SlotScheduler(
        [config],
        StaticModels({"default": (config, client)}),
        max_queue=10,
        monotonic=asyncio.get_running_loop().time,
    )


@virtual_time
async def test_server_is_probed_once_and_only_when_the_first_lease_needs_it() -> None:
    client = ProbedClient(Capabilities(slots=1, slot_pinning=True))
    scheduler = probed_scheduler(client)
    assert client.probes == 0
    assert scheduler.stats()["default"]["slots"] is None

    calls = Calls(scheduler)
    calls.start("a")
    calls.start("b")
    await calls.finish()

    assert client.probes == 1
    assert scheduler.stats()["default"]["slots"] == 1
    assert [lease.queue_ms for lease in calls.leases.values()] == pytest.approx([0, 2000])


@virtual_time
async def test_failed_probe_fails_that_lease_and_the_next_lease_probes_again() -> None:
    client = ProbedClient(Capabilities(slots=1, slot_pinning=True), failures=1)
    scheduler = probed_scheduler(client)

    with pytest.raises(ConnectionError):
        async with scheduler.lease(endpoint="default", session_id="s", tenant_id="t"):
            pass
    async with scheduler.lease(endpoint="default", session_id="s", tenant_id="t") as lease:
        assert lease.slot_id == 0
    assert client.probes == 2


@virtual_time
async def test_unknown_endpoint_is_not_found() -> None:
    scheduler = make_scheduler()
    with pytest.raises(NotFound):
        async with scheduler.lease(endpoint="missing", session_id="s", tenant_id="t"):
            pass


@virtual_time
async def test_endpoints_do_not_share_slots() -> None:
    configs = [endpoint("small", slots=1), endpoint("large", slots=1)]
    models = StaticModels({config.name: (config, NullModelClient()) for config in configs})
    scheduler = SlotScheduler(
        configs, models, max_queue=10, monotonic=asyncio.get_running_loop().time
    )

    async with (
        scheduler.lease(endpoint="small", session_id="s", tenant_id="t") as small,
        scheduler.lease(endpoint="large", session_id="s", tenant_id="t") as large,
    ):
        assert (small.queue_ms, large.queue_ms) == (0, 0)
        stats = scheduler.stats()
        assert (stats["small"]["running"], stats["large"]["running"]) == (1, 1)


@virtual_time
async def test_slot_id_is_hidden_but_the_limit_holds_when_the_server_does_not_pin() -> None:
    calls = Calls(make_scheduler(slots=2, pinning=False))
    for name in ("a", "b", "c"):
        calls.start(name)
    await calls.finish()

    assert [lease.slot_id for lease in calls.leases.values()] == [None, None, None]
    assert [lease.queue_ms for lease in calls.leases.values()] == pytest.approx([0, 0, 2000])


# ---------------------------------------------------------------------------- fairness


@virtual_time
async def test_waiters_of_one_tenant_are_served_in_arrival_order() -> None:
    calls = Calls(make_scheduler(slots=1))
    names = [f"c{n}" for n in range(5)]
    for name in names:
        calls.start(name)
    await calls.finish()

    assert calls.order == names
    waits = [calls.leases[name].queue_ms for name in names]
    assert waits == pytest.approx([0, 2000, 4000, 6000, 8000])


@virtual_time
async def test_flooding_tenant_delays_another_tenant_by_at_most_one_service_time() -> None:
    scheduler = make_scheduler(slots=4)
    calls = Calls(scheduler)
    for n in range(54):
        calls.start(f"flood{n}", tenant="flooder")
    await asyncio.sleep(1)
    assert load(scheduler) == (4, 50)

    calls.start("single", tenant="other")
    await calls.finish()

    # It waits for the rest of one running call and no longer, with 50 calls queued before it.
    assert calls.leases["single"].queue_ms == pytest.approx(1000)
    assert calls.order.index("single") == 4


@virtual_time
async def test_tenant_with_fewest_running_calls_goes_next() -> None:
    calls = Calls(make_scheduler(slots=3))
    calls.start("a1", tenant="a", service_s=10)
    calls.start("a2", tenant="a", service_s=10)
    calls.start("b1", tenant="b", service_s=2)
    calls.start("a3", tenant="a")
    calls.start("b2", tenant="b")
    await asyncio.sleep(3)

    # b1 ended at t=2. Tenant a still runs two calls and b none, so b2 passes the older a3.
    assert calls.order == ["a1", "a2", "b1", "b2"]
    await calls.finish()
    assert calls.order[-1] == "a3"


@virtual_time
async def test_tenants_with_equal_running_calls_take_turns() -> None:
    calls = Calls(make_scheduler(slots=1))
    calls.start("a1", tenant="a")
    for name in ("a2", "a3"):
        calls.start(name, tenant="a")
    for name in ("b1", "b2"):
        calls.start(name, tenant="b")
    await calls.finish()

    # Nobody is running when the slot frees, so the tenant served longest ago goes next,
    # even though tenant a's waiters are older.
    assert calls.order == ["a1", "b1", "a2", "b2", "a3"]


# ---------------------------------------------------------------------------- affinity


@virtual_time
async def test_session_gets_its_previous_slot_when_it_is_free() -> None:
    scheduler = make_scheduler(slots=3)
    first = Calls(scheduler)
    for session in ("s1", "s2", "s3"):
        first.start(session)
    await first.finish()
    assert [first.slot(session) for session in ("s1", "s2", "s3")] == [0, 1, 2]

    again = Calls(scheduler)
    again.start("s2")
    await again.finish()

    assert again.slot("s2") == 1
    assert scheduler.stats()["default"]["affinity_hits"] == 1


@virtual_time
async def test_other_sessions_get_the_least_recently_used_free_slot() -> None:
    scheduler = make_scheduler(slots=3)
    first = Calls(scheduler)
    first.start("s1", service_s=3)
    first.start("s2", service_s=1)
    first.start("s3", service_s=2)
    await first.finish()

    # The slots were released in the order 1, 2, 0.
    later = Calls(scheduler)
    for session in ("s4", "s5", "s6"):
        later.start(session)
    await later.finish()

    assert [later.slot(session) for session in ("s4", "s5", "s6")] == [1, 2, 0]
    assert scheduler.stats()["default"]["affinity_hits"] == 0


@virtual_time
async def test_unused_slots_fill_first_and_the_cache_follows_the_session() -> None:
    scheduler = make_scheduler(slots=3)

    async def slot_for(session: str, *, during: tuple[str, ...] = ()) -> list[int | None]:
        """The slot `session` gets, then the slots the `during` sessions get while it runs."""
        async with scheduler.lease(endpoint="default", session_id=session, tenant_id="t") as lease:
            return [lease.slot_id] + [(await slot_for(other))[0] for other in during]

    # A slot nobody has used is taken before a slot that holds some session's prompt.
    assert [await slot_for(session) for session in ("s1", "s2", "s3")] == [[0], [1], [2]]
    # s4 is new and takes slot 0, the least recently used. While it runs there, s1 cannot
    # have its old slot back and takes the least recently used free one instead.
    assert await slot_for("s4", during=("s1",)) == [0, 1]
    assert scheduler.stats()["default"]["affinity_hits"] == 0
    # From then on slot 1 is where s1's prompt is cached.
    assert await slot_for("s1") == [1]
    assert scheduler.stats()["default"]["affinity_hits"] == 1


# ---------------------------------------------------------------------------- overload


@virtual_time
async def test_queue_full_carries_a_retry_hint_from_recent_service_times() -> None:
    scheduler = make_scheduler(slots=2, max_queue=3)
    warm_up = Calls(scheduler)
    warm_up.start("w1", service_s=2)
    warm_up.start("w2", service_s=4)
    await warm_up.finish()

    calls = Calls(scheduler)
    for n in range(5):
        calls.start(f"c{n}", service_s=10)
    await settle()
    assert load(scheduler) == (2, 3)

    with pytest.raises(QueueFull) as full:
        async with scheduler.lease(endpoint="default", session_id="late", tenant_id="t2"):
            pass

    # Four grants are owed before a slot would reach this call (three waiters, then itself),
    # and with a mean service time of 3 s on 2 slots a grant comes every 1.5 s.
    assert full.value.retry_after_s == pytest.approx(6.0)
    assert load(scheduler) == (2, 3)
    await calls.finish()


@virtual_time
async def test_retry_hint_assumes_ten_seconds_until_a_lease_has_finished() -> None:
    scheduler = make_scheduler(slots=1, max_queue=0)
    async with scheduler.lease(endpoint="default", session_id="s1", tenant_id="t"):
        with pytest.raises(QueueFull) as full:
            async with scheduler.lease(endpoint="default", session_id="s2", tenant_id="t"):
                pass
    assert full.value.retry_after_s == pytest.approx(10.0)


@virtual_time
async def test_cancelled_waiter_frees_its_place_in_the_queue() -> None:
    scheduler = make_scheduler(slots=1, max_queue=1)
    calls = Calls(scheduler)
    calls.start("holder")
    waiter = calls.start("waiter")
    await settle()
    with pytest.raises(QueueFull):
        async with scheduler.lease(endpoint="default", session_id="late", tenant_id="t"):
            pass

    waiter.cancel()
    calls.start("late")
    await calls.finish()

    assert calls.order == ["holder", "late"]


# ---------------------------------------------------------------------------- queue notice


async def noticed(
    scheduler: SlotScheduler, name: str, said: list[tuple[str, object]], tenant: str = "t1"
) -> None:
    """A two-second call that writes down what it is told about queueing, and its slot."""

    async def queued(ahead: int) -> None:
        said.append((name, ahead))

    async with scheduler.lease(
        endpoint="default", session_id=name, tenant_id=tenant, on_queued=queued
    ):
        said.append((name, "slot"))
        await asyncio.sleep(2)


@virtual_time
async def test_a_call_that_has_to_queue_is_told_once_how_many_were_waiting_before_it() -> None:
    scheduler = make_scheduler(slots=1)
    said: list[tuple[str, object]] = []

    await asyncio.gather(
        noticed(scheduler, "a", said),
        noticed(scheduler, "b", said),
        noticed(scheduler, "c", said, tenant="t2"),
    )

    assert said == [("a", "slot"), ("b", 0), ("c", 1), ("c", "slot"), ("b", "slot")]


@virtual_time
async def test_a_call_that_finds_a_slot_free_is_told_nothing() -> None:
    scheduler = make_scheduler(slots=2)
    said: list[tuple[str, object]] = []

    await asyncio.gather(noticed(scheduler, "a", said), noticed(scheduler, "b", said))
    await noticed(scheduler, "c", said)

    assert said == [("a", "slot"), ("b", "slot"), ("c", "slot")]


@virtual_time
async def test_a_call_refused_because_the_queue_is_full_is_told_nothing() -> None:
    scheduler = make_scheduler(slots=1, max_queue=1)
    said: list[tuple[str, object]] = []
    first = asyncio.create_task(noticed(scheduler, "a", said))
    second = asyncio.create_task(noticed(scheduler, "b", said))
    await settle()

    with pytest.raises(QueueFull):
        await noticed(scheduler, "c", said)

    await asyncio.gather(first, second)
    assert said == [("a", "slot"), ("b", 0), ("b", "slot")]


class Telling:
    """A notice that takes as long as the test lets it."""

    def __init__(self) -> None:
        self.begun = asyncio.Event()
        self.finish = asyncio.Event()

    async def __call__(self, ahead: int) -> None:
        self.begun.set()
        await self.finish.wait()


@virtual_time
async def test_a_call_cancelled_while_it_is_being_told_leaves_the_queue() -> None:
    scheduler = make_scheduler(slots=1)
    telling = Telling()

    async def call() -> None:
        async with scheduler.lease(
            endpoint="default", session_id="w", tenant_id="t", on_queued=telling
        ):
            raise AssertionError("it was cancelled before it got a slot")

    async with scheduler.lease(endpoint="default", session_id="holder", tenant_id="t"):
        waiter = asyncio.create_task(call())
        await telling.begun.wait()
        assert load(scheduler) == (1, 1)
        waiter.cancel()
        await settle()
        assert load(scheduler) == (1, 0)
    assert load(scheduler) == (0, 0)


@virtual_time
async def test_a_slot_granted_while_a_call_is_being_told_is_taken_or_passed_on() -> None:
    scheduler = make_scheduler(slots=1)
    told, cancelled = Telling(), Telling()
    got_slot: list[str] = []

    async def call(name: str, notice: Telling) -> None:
        async with scheduler.lease(
            endpoint="default", session_id=name, tenant_id="t", on_queued=notice
        ):
            got_slot.append(name)

    async with scheduler.lease(endpoint="default", session_id="holder", tenant_id="t"):
        first = asyncio.create_task(call("cancelled", cancelled))
        await cancelled.begun.wait()
        second = asyncio.create_task(call("told", told))
        await told.begun.wait()
    # Leaving the lease granted the slot to the first call, which is still being told.
    assert load(scheduler) == (1, 1)

    first.cancel()
    await settle()
    assert load(scheduler) == (1, 0)  # the slot went on to the second call
    told.finish.set()
    await second

    assert got_slot == ["told"]
    assert load(scheduler) == (0, 0)


@virtual_time
async def test_a_notice_that_fails_fails_the_call_and_leaves_the_queue() -> None:
    scheduler = make_scheduler(slots=1)

    async def broken(ahead: int) -> None:
        raise RuntimeError("the bus is gone")

    async with scheduler.lease(endpoint="default", session_id="holder", tenant_id="t"):
        with pytest.raises(RuntimeError, match="the bus is gone"):
            async with scheduler.lease(
                endpoint="default", session_id="w", tenant_id="t", on_queued=broken
            ):
                raise AssertionError("it never got a slot")
        assert load(scheduler) == (1, 0)
    assert load(scheduler) == (0, 0)


# ---------------------------------------------------------------------------- cancellation


@virtual_time
async def test_cancelled_waiter_leaves_no_trace() -> None:
    scheduler = make_scheduler(slots=1)
    calls = Calls(scheduler)
    calls.start("holder", tenant="a")
    cancelled = calls.start("cancelled", tenant="b")
    calls.start("patient", tenant="c")
    await settle()

    cancelled.cancel()
    assert load(scheduler) == (1, 1)  # true at once, before the cancelled task has run
    await settle()
    assert tenant_load(scheduler) == {
        "tenants_running": 1,
        "tenants_waiting": 1,
        "max_running_per_tenant": 1,
        "max_waiting_per_tenant": 1,
    }

    await calls.finish()
    assert calls.order == ["holder", "patient"]
    assert calls.leases["patient"].queue_ms == pytest.approx(2000)
    assert scheduler.stats()["default"]["leases_granted"] == 2


@virtual_time
async def test_slot_is_given_back_when_the_body_raises_or_is_cancelled() -> None:
    scheduler = make_scheduler(slots=1)

    with pytest.raises(RuntimeError):
        async with scheduler.lease(endpoint="default", session_id="s", tenant_id="t"):
            raise RuntimeError("the model call failed")
    assert load(scheduler) == (0, 0)

    calls = Calls(scheduler)
    holder = calls.start("holder", service_s=100)
    await settle()
    holder.cancel()
    await settle()
    assert load(scheduler) == (0, 0)

    async with scheduler.lease(endpoint="default", session_id="s", tenant_id="t") as lease:
        assert lease.queue_ms == 0


@virtual_time
async def test_slot_granted_to_a_waiter_cancelled_in_the_same_turn_goes_to_the_next() -> None:
    scheduler = make_scheduler(slots=1)
    calls = Calls(scheduler)
    async with scheduler.lease(endpoint="default", session_id="holder", tenant_id="t1"):
        first = calls.start("first")
        calls.start("second")
        await settle()
    # Leaving the lease granted the slot to `first`, whose task has not run since.
    first.cancel()
    await asyncio.sleep(1)

    assert calls.order == ["second"]
    assert load(scheduler) == (1, 0)
    await calls.finish()
    assert scheduler.stats()["default"]["leases_granted"] == 2


@virtual_time
async def test_slot_freed_while_a_cancelled_waiter_is_still_queued_goes_to_the_next() -> None:
    scheduler = make_scheduler(slots=1)
    calls = Calls(scheduler)
    async with scheduler.lease(endpoint="default", session_id="holder", tenant_id="t1"):
        first = calls.start("first")
        calls.start("second")
        calls.start("third")
        await settle()
        first.cancel()  # its task has not run since, so it is still in the queue
    await asyncio.sleep(1)

    assert calls.order == ["second"]
    assert load(scheduler) == (1, 1)
    await calls.finish()
    assert calls.order == ["second", "third"]
    assert scheduler.stats()["default"]["leases_granted"] == 3


# ---------------------------------------------------------------------------- a hung server


def timed_out(*, hung: bool) -> ModelError:
    return ModelError("timeout", "no answer within 600 s", retryable=True, hung=hung)


@virtual_time
async def test_a_hung_server_fails_the_calls_of_every_tenant_that_wait_for_it_at_once() -> None:
    scheduler = make_scheduler(slots=1, max_queue=3)
    calls = Calls(scheduler)
    calls.start("holder", tenant="a", service_s=600, fault=timed_out(hung=True))
    for name in ("a1", "b1", "b2"):
        calls.start(name, tenant=name[0])
    await settle()
    assert load(scheduler) == (1, 3)

    await asyncio.wait(calls.tasks.values())

    assert asyncio.get_running_loop().time() == pytest.approx(600)
    assert calls.order == ["holder"]
    faults = [str(task.exception()) for task in calls.tasks.values()]
    assert faults == ["no answer within 600 s"] * 4
    assert load(scheduler) == (0, 0)
    assert set(tenant_load(scheduler).values()) == {0}

    # The slot and the places in the queue are free again, and nobody was taken for served:
    # tenant b has had no slot yet, so its call goes first.
    again = Calls(scheduler)
    for name in ("a1", "a2", "a3", "b1"):
        again.start(name, tenant=name[0])
    await again.finish()
    assert again.order == ["a1", "b1", "a2", "a3"]


@virtual_time
async def test_a_call_that_timed_out_on_a_server_that_answers_fails_nobody_else() -> None:
    scheduler = make_scheduler(slots=1)
    calls = Calls(scheduler)
    slow = calls.start("slow", service_s=600, fault=timed_out(hung=False))
    calls.start("next")
    calls.start("last")

    await asyncio.wait(calls.tasks.values())

    assert isinstance(slow.exception(), ModelError)
    assert calls.order == ["slow", "next", "last"]
    assert calls.leases["next"].queue_ms == pytest.approx(600_000)


SLOTS = 2


class Client:
    """A caller in the property test: it holds its lease until the test lets it finish."""

    def __init__(self, scheduler: SlotScheduler, tenant: str, session: str) -> None:
        self.tenant = tenant
        self.state = "waiting"  # then "holding", then "gone"
        self.slot: int | None = None
        self.served = False
        self.fault: Exception | None = None  # what the call ends with
        self.done = asyncio.Event()
        self.task = asyncio.create_task(self._run(scheduler, session))

    async def _run(self, scheduler: SlotScheduler, session: str) -> None:
        try:
            async with scheduler.lease(
                endpoint="default", session_id=session, tenant_id=self.tenant
            ) as lease:
                self.state, self.slot, self.served = "holding", lease.slot_id, True
                await self.done.wait()
                if self.fault is not None:
                    raise self.fault
        finally:
            self.state = "gone"

    def finish(self, ending: str) -> None:
        if ending != "answered":
            self.fault = timed_out(hung=ending == "hung")
        self.done.set()


def in_state(clients: list[Client], state: str) -> list[Client]:
    return [client for client in clients if client.state == state]


def check_invariants(scheduler: SlotScheduler, clients: list[Client]) -> None:
    holders, waiters = in_state(clients, "holding"), in_state(clients, "waiting")
    assert len({client.slot for client in holders}) == len(holders) <= SLOTS
    # No lost wake-up: a slot is never free while somebody waits for one.
    assert len(holders) == min(SLOTS, len(holders) + len(waiters))
    assert load(scheduler) == (len(holders), len(waiters))
    tenants_running, most_running = spread([client.tenant for client in holders])
    tenants_waiting, most_waiting = spread([client.tenant for client in waiters])
    assert tenant_load(scheduler) == {
        "tenants_running": tenants_running,
        "tenants_waiting": tenants_waiting,
        "max_running_per_tenant": most_running,
        "max_waiting_per_tenant": most_waiting,
    }


Op = tuple[object, ...]

arrivals = st.tuples(st.just("arrive"), st.integers(0, 2), st.integers(0, 3))
endings = st.sampled_from(["answered", "failed", "hung"])
# Arrivals are drawn twice as often as each other operation, and a run has at least 12
# operations, so most runs build a queue for the cancellations to hit.
operations = st.lists(
    st.one_of(
        arrivals,
        arrivals,
        st.tuples(st.just("finish"), st.integers(0, 50), endings),
        st.tuples(st.just("cancel"), st.integers(0, 50)),
        st.tuples(
            st.just("hand_over"),
            st.integers(0, 50),
            st.frozensets(st.integers(0, 4)),
            st.booleans(),
            endings,
        ),
    ),
    min_size=12,
    max_size=60,
)


async def apply(op: Op, scheduler: SlotScheduler, clients: list[Client]) -> None:
    holders, waiters = in_state(clients, "holding"), in_state(clients, "waiting")
    match op:
        case ("arrive", int(tenant), int(session)):
            clients.append(Client(scheduler, f"t{tenant}", f"s{session}"))
        case ("finish", int(index), str(ending)) if holders:
            holders[index % len(holders)].finish(ending)
        case ("cancel", int(index)) if holders or waiters:
            live = holders + waiters
            live[index % len(live)].task.cancel()
        case ("hand_over", int(index), frozenset() as doomed, bool(granted), str(end)) if holders:
            # A holder finishes and waiters are cancelled in the same turn of the loop:
            # either before its release reaches the queue, where the cancelled waiters still
            # are, or just after, when one of them has been granted the slot but not run, or
            # all of them have been failed with a hung server and have not run.
            holders[index % len(holders)].finish(end)
            if granted:
                await asyncio.sleep(0)
            for position in doomed:
                if position < len(waiters):
                    waiters[position].task.cancel()


@settings(max_examples=300, deadline=None)
@given(ops=operations)
@virtual_time
async def test_slots_are_never_leaked_under_random_cancellation(ops: list[Op]) -> None:
    scheduler = make_scheduler(slots=SLOTS)
    clients: list[Client] = []

    for op in ops:
        await apply(op, scheduler, clients)
        await settle()
        check_invariants(scheduler, clients)

    for client in clients:
        client.done.set()
    await settle()
    await asyncio.gather(*(client.task for client in clients), return_exceptions=True)

    assert all(client.state == "gone" for client in clients)
    unserved = [client.task for client in clients if not client.served]
    assert all(task.cancelled() or isinstance(task.exception(), ModelError) for task in unserved)
    stats = scheduler.stats()["default"]
    assert (stats["running"], stats["waiting"]) == (0, 0)
    assert set(tenant_load(scheduler).values()) == {0}
    assert stats["leases_granted"] == sum(client.served for client in clients)


# ---------------------------------------------------------------------------- stats


@virtual_time
async def test_stats_report_load_and_totals_per_endpoint_and_name_no_tenant() -> None:
    scheduler = make_scheduler(slots=2)
    calls = Calls(scheduler)
    calls.start("a1", tenant="a", session="s1", service_s=2)
    calls.start("a2", tenant="a", session="s2", service_s=5)
    calls.start("b1", tenant="b", session="s3", service_s=1)
    calls.start("a3", tenant="a", session="s4", service_s=1)
    await asyncio.sleep(1)

    assert scheduler.stats() == {
        "default": {
            "slots": 2,
            "running": 2,
            "waiting": 2,
            "tenants_running": 1,
            "tenants_waiting": 2,
            "max_running_per_tenant": 2,
            "max_waiting_per_tenant": 1,
            "leases_granted": 2,
            "affinity_hits": 0,
            "queue_wait_ms_total": 0.0,
            "queue_wait_ms_max": 0.0,
        }
    }

    await calls.finish()  # b1 waited 2 s and a3 waited 3 s
    calls.start("a4", tenant="a", session="s2", service_s=1)  # s2's slot is free: no wait
    await calls.finish()

    assert scheduler.stats() == {
        "default": {
            "slots": 2,
            "running": 0,
            "waiting": 0,
            "tenants_running": 0,
            "tenants_waiting": 0,
            "max_running_per_tenant": 0,
            "max_waiting_per_tenant": 0,
            "leases_granted": 5,
            "affinity_hits": 1,
            "queue_wait_ms_total": 5000.0,
            "queue_wait_ms_max": 3000.0,
        }
    }


@virtual_time
async def test_the_metrics_of_a_busy_scheduler_name_no_tenant_and_no_session() -> None:
    """`/metrics` needs no key, so what it serves must not tell one tenant about another."""
    scheduler = make_scheduler(slots=1)
    calls = Calls(scheduler)
    calls.start("held", tenant="acme", session="alpha")
    calls.start("queued", tenant="rival", session="bravo")
    calls.start("behind", tenant="rival", session="charlie")
    await settle()

    metrics = Metrics()
    metrics.expose(scheduler)
    text = metrics.render().decode()

    for name in ("acme", "rival", "alpha", "bravo", "charlie"):
        assert name not in text
    lines = text.splitlines()
    assert 'singletree_scheduler_stat{stat="default.running"} 1.0' in lines
    assert 'singletree_scheduler_stat{stat="default.tenants_running"} 1.0' in lines
    assert 'singletree_scheduler_stat{stat="default.tenants_waiting"} 1.0' in lines
    assert 'singletree_scheduler_stat{stat="default.max_waiting_per_tenant"} 2.0' in lines
    await calls.finish()

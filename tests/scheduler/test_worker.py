"""Worker: claiming, heartbeats, releasing by outcome, failures, and draining on stop."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest

from singletree.bus.memory import MemoryBus
from singletree.events import SessionConfig, UserMessage
from singletree.metrics import Metrics
from singletree.protocols import DriveResult, NotFound
from singletree.scheduler.worker import Worker
from singletree.store.memory import MemoryStore

from .virtual_time import virtual_time

LEASE_S = 30.0
GRACE_S = 5.0

Body = Callable[[str, int], Awaitable[DriveResult]]


class RecordingStore(MemoryStore):
    """MemoryStore on the loop's clock that records lease traffic and can inject faults."""

    def __init__(self) -> None:
        super().__init__(monotonic=asyncio.get_running_loop().time)
        self.releases: list[tuple[str, int, bool]] = []
        self.heartbeats: list[float] = []  # when each heartbeat reached the store
        self.heartbeat_error: Exception | None = None
        self.claim_errors: list[Exception] = []

    async def claim(self, worker_id: str, *, lease_s: float, limit: int = 1) -> list[str]:
        if self.claim_errors:
            raise self.claim_errors.pop()
        return await super().claim(worker_id, lease_s=lease_s, limit=limit)

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        if self.heartbeat_error is not None:
            raise self.heartbeat_error
        self.heartbeats.append(asyncio.get_running_loop().time())
        return await super().heartbeat(session_id, worker_id, lease_s=lease_s)

    async def release(
        self, session_id: str, worker_id: str, *, seen_seq: int, waiting: bool = False
    ) -> None:
        self.releases.append((session_id, seen_seq, waiting))
        await super().release(session_id, worker_id, seen_seq=seen_seq, waiting=waiting)

    async def queue_session(self) -> str:
        """A session with one unprocessed user message: head 2, status queued."""
        tenant = await self.get_tenant_by_name("acme") or await self.create_tenant("acme")
        session = await self.create_session(tenant.id, SessionConfig())
        await self.add_input(session.id)
        return session.id

    async def add_input(self, session_id: str) -> None:
        await self.append(session_id, [UserMessage(message_id="m", text="hi")], wake=True)

    async def status(self, session_id: str) -> str:
        record = await self.get_session(session_id)
        assert record is not None
        return record.status


class FakeDriver:
    """A SessionDriver whose work is the test's `body(session_id, head_seq)`."""

    def __init__(self, store: MemoryStore, body: Body) -> None:
        self._store = store
        self._body = body
        self.calls: list[tuple[str, float]] = []  # session and start time of every drive
        self.cancelled: list[str] = []
        self.running = 0
        self.peak = 0

    async def drive(self, session_id: str, *, worker_id: str) -> DriveResult:
        self.calls.append((session_id, asyncio.get_running_loop().time()))
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            record = await self._store.get_session(session_id)
            assert record is not None
            return await self._body(session_id, record.head_seq)
        except asyncio.CancelledError:
            self.cancelled.append(session_id)
            raise
        finally:
            self.running -= 1

    @property
    def driven(self) -> list[str]:
        return [session_id for session_id, _ in self.calls]


def works_for(seconds: float) -> Body:
    async def body(session_id: str, head_seq: int) -> DriveResult:
        await asyncio.sleep(seconds)
        return DriveResult(outcome="idle", seen_seq=head_seq)

    return body


class Rig:
    """A worker on a recording store, a memory bus and a fake driver."""

    def __init__(self, body: Body, *, concurrency: int = 2) -> None:
        self.store = RecordingStore()
        self.bus = MemoryBus()
        self.driver = FakeDriver(self.store, body)
        self.metrics = Metrics()
        self._worker = Worker(
            self.store,
            self.bus,
            self.driver,
            worker_id="w1",
            concurrency=concurrency,
            lease_s=LEASE_S,
            grace_s=GRACE_S,
            metrics=self.metrics,
        )
        self._stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self._worker.run(self._stop))

    def failures(self, kind: str) -> float | None:
        labels = {"kind": kind}
        return self.metrics.registry.get_sample_value("singletree_worker_failures_total", labels)

    async def stop(self) -> None:
        assert self.task is not None
        self._stop.set()
        await self.task

    async def run_for(self, seconds: float) -> None:
        self.start()
        await asyncio.sleep(seconds)
        await self.stop()


def now() -> float:
    return asyncio.get_running_loop().time()


def records_about(caplog: pytest.LogCaptureFixture, message: str) -> list[logging.LogRecord]:
    return [record for record in caplog.records if message in record.getMessage()]


# ---------------------------------------------------------------------------- claiming


@virtual_time
async def test_claims_respect_capacity() -> None:
    rig = Rig(works_for(1.0), concurrency=2)
    sessions = [await rig.store.queue_session() for _ in range(5)]

    await rig.run_for(10)

    assert rig.driver.peak == 2
    assert sorted(rig.driver.driven) == sorted(sessions)
    # Two at a time, each batch claimed as soon as the one before it ends.
    assert [started for _, started in rig.driver.calls] == pytest.approx([0, 0, 1, 1, 2])
    assert [await rig.store.status(session) for session in sessions] == ["idle"] * 5


@virtual_time
async def test_announced_work_is_claimed_at_once_and_unannounced_work_at_the_next_poll() -> None:
    rig = Rig(works_for(0.1))
    rig.start()

    await asyncio.sleep(0.25)
    await rig.store.queue_session()
    await rig.bus.notify_work()
    await asyncio.sleep(0.25)
    assert [started for _, started in rig.driver.calls] == pytest.approx([0.25])

    await rig.store.queue_session()
    await asyncio.sleep(1)
    assert len(rig.driver.calls) == 2
    assert rig.driver.calls[1][1] <= 1.5
    await rig.stop()


@virtual_time
async def test_release_passes_the_drivers_seen_seq_and_marks_waiting() -> None:
    async def body(session_id: str, head_seq: int) -> DriveResult:
        return DriveResult(outcome="waiting", seen_seq=head_seq)

    rig = Rig(body)
    session = await rig.store.queue_session()

    await rig.run_for(1)

    assert rig.store.releases == [(session, 2, True)]
    assert await rig.store.status(session) == "waiting"


@virtual_time
async def test_input_that_arrives_while_a_drive_is_finishing_is_picked_up_again() -> None:
    async def body(session_id: str, head_seq: int) -> DriveResult:
        if len(rig.driver.calls) == 1:
            # The driver has decided there is nothing left to do; then a message lands.
            await rig.store.add_input(session_id)
        return DriveResult(outcome="idle", seen_seq=head_seq)

    rig = Rig(body)
    session = await rig.store.queue_session()

    await rig.run_for(0.5)

    # Nobody announced the late message: the release with seen_seq=2 kept the session queued.
    assert rig.store.releases == [(session, 2, False), (session, 3, False)]
    assert [started for _, started in rig.driver.calls] == pytest.approx([0, 0])
    assert await rig.store.status(session) == "idle"


# ---------------------------------------------------------------------------- leases


@virtual_time
async def test_heartbeats_extend_the_lease_while_a_drive_runs() -> None:
    rig = Rig(works_for(95))
    session = await rig.store.queue_session()
    rig.start()

    await asyncio.sleep(92)
    assert rig.store.heartbeats == pytest.approx([10 * n for n in range(1, 10)])
    assert await rig.store.claim("w2", lease_s=LEASE_S) == []
    assert await rig.store.status(session) == "running"

    await asyncio.sleep(10)
    assert rig.store.releases == [(session, 2, False)]
    await asyncio.sleep(30)
    assert len(rig.store.heartbeats) == 9  # the heartbeat stopped with the drive
    await rig.stop()


@virtual_time
async def test_lost_lease_cancels_the_drive_and_releases_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = Rig(works_for(100), concurrency=1)
    stolen = await rig.store.queue_session()
    rig.store.heartbeat_error = ConnectionError("the database is unreachable")
    rig.start()

    # Without heartbeats the lease runs out at t=30, and another worker takes the session.
    await asyncio.sleep(31)
    assert await rig.store.claim("w2", lease_s=1000) == [stolen]
    rig.store.heartbeat_error = None
    await asyncio.sleep(10)

    # The heartbeat at t=40 found the lease gone.
    assert rig.driver.cancelled == [stolen]
    assert rig.store.releases == []
    assert [record.session_id for record in records_about(caplog, "lease lost")] == [stolen]

    other = await rig.store.queue_session()
    await asyncio.sleep(120)
    assert rig.store.releases == [(other, 2, False)]
    await rig.stop()


@virtual_time
async def test_lost_lease_outcome_releases_nothing() -> None:
    async def body(session_id: str, head_seq: int) -> DriveResult:
        return DriveResult(outcome="lost_lease", seen_seq=head_seq)

    rig = Rig(body)
    await rig.store.queue_session()

    await rig.run_for(0.5)

    assert len(rig.driver.calls) == 1
    assert rig.store.releases == []


@virtual_time
async def test_session_reclaimed_after_its_lease_expired_is_not_driven_twice() -> None:
    rig = Rig(works_for(100))
    session = await rig.store.queue_session()
    rig.store.heartbeat_error = ConnectionError("the database is restarting")
    rig.start()

    # With heartbeats failing the lease runs out at t=30 and this worker claims it again.
    await asyncio.sleep(45)
    assert await rig.store.status(session) == "running"
    assert rig.driver.driven == [session]

    rig.store.heartbeat_error = None
    await asyncio.sleep(60)
    assert rig.driver.driven == [session]
    assert rig.store.releases == [(session, 2, False)]
    assert await rig.store.status(session) == "idle"
    await rig.stop()


# ---------------------------------------------------------------------------- failures


@virtual_time
async def test_crashing_drive_is_logged_and_retried_and_the_loop_goes_on(
    caplog: pytest.LogCaptureFixture,
) -> None:
    crashes = [ValueError("engine bug")]

    async def body(session_id: str, head_seq: int) -> DriveResult:
        if session_id == fragile and crashes:
            raise crashes.pop()
        return DriveResult(outcome="idle", seen_seq=head_seq)

    rig = Rig(body)
    fragile = await rig.store.queue_session()
    sturdy = await rig.store.queue_session()

    await rig.run_for(1)

    assert rig.store.releases == [(fragile, 0, False), (sturdy, 2, False), (fragile, 2, False)]
    assert rig.driver.driven == [fragile, sturdy, fragile]
    (record,) = records_about(caplog, "drive failed")
    assert record.session_id == fragile
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], ValueError)
    assert rig.failures("drive") == 1


@virtual_time
async def test_a_session_deleted_while_it_is_driven_is_no_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="singletree.scheduler.worker")

    async def body(session_id: str, head_seq: int) -> DriveResult:
        await rig.store.delete_session(session_id)
        await rig.store.read(session_id)
        raise AssertionError("reading a deleted session raises")

    rig = Rig(body)
    session = await rig.store.queue_session()

    await rig.run_for(1)

    assert rig.driver.driven == [session]
    (record,) = caplog.records
    assert record.getMessage() == "session deleted while it was at work"
    assert (record.levelname, record.session_id, record.exc_info) == ("INFO", session, None)
    assert rig.failures("drive") == 0
    assert rig.store.releases == []


@virtual_time
async def test_a_deletion_that_a_heartbeat_finds_first_is_no_lost_lease(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="singletree.scheduler.worker")
    rig = Rig(works_for(100))
    session = await rig.store.queue_session()
    rig.start()

    await asyncio.sleep(5)
    await rig.store.delete_session(session)
    await asyncio.sleep(10)

    assert rig.driver.cancelled == [session]
    assert [record.getMessage() for record in caplog.records] == [
        "session deleted while it was at work"
    ]
    await rig.stop()


@virtual_time
async def test_something_else_that_is_not_found_is_a_failure_as_before(
    caplog: pytest.LogCaptureFixture,
) -> None:
    missing = [NotFound("endpoint large")]

    async def body(session_id: str, head_seq: int) -> DriveResult:
        if missing:
            raise missing.pop()
        return DriveResult(outcome="idle", seen_seq=head_seq)

    rig = Rig(body)
    session = await rig.store.queue_session()

    await rig.run_for(1)

    assert len(records_about(caplog, "drive failed")) == 1
    assert rig.failures("drive") == 1
    assert rig.store.releases == [(session, 0, False), (session, 2, False)]


@virtual_time
async def test_session_that_fails_five_times_in_a_row_is_parked_until_new_input(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def body(session_id: str, head_seq: int) -> DriveResult:
        raise ValueError("engine bug")

    rig = Rig(body)
    session = await rig.store.queue_session()
    rig.start()

    await asyncio.sleep(5)
    assert rig.store.releases == [(session, 0, False)] * 4 + [(session, 2, True)]
    assert await rig.store.status(session) == "waiting"
    assert [record.session_id for record in records_about(caplog, "poisoned")] == [session]
    assert rig.metrics.registry.get_sample_value("singletree_sessions_poisoned_total") == 1

    await rig.store.add_input(session)
    await asyncio.sleep(5)
    assert len(rig.driver.calls) == 10  # new input earns five more attempts
    assert rig.store.releases[-1] == (session, 3, True)
    await rig.stop()


@virtual_time
async def test_success_resets_the_failure_count() -> None:
    steps = iter(["crash"] * 4 + ["more input"] + ["crash"] * 4 + ["done"])

    async def body(session_id: str, head_seq: int) -> DriveResult:
        step = next(steps)
        if step == "crash":
            raise ValueError("engine bug")
        if step == "more input":
            await rig.store.add_input(session_id)  # keeps the session queued for another drive
        return DriveResult(outcome="idle", seen_seq=head_seq)

    rig = Rig(body)
    session = await rig.store.queue_session()

    await rig.run_for(1)

    # Eight failures, but never five in a row: the session is never parked.
    assert rig.store.releases == (
        [(session, 0, False)] * 4 + [(session, 2, False)] + [(session, 0, False)] * 4
    ) + [(session, 3, False)]
    assert await rig.store.status(session) == "idle"


@virtual_time
async def test_failing_claim_is_logged_and_the_worker_keeps_serving(
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig = Rig(works_for(0.1))
    rig.store.claim_errors = [ConnectionError("the database is restarting")]
    session = await rig.store.queue_session()

    await rig.run_for(3)

    assert rig.driver.driven == [session]
    assert rig.driver.calls[0][1] == pytest.approx(1.0)
    assert len(records_about(caplog, "worker loop failed")) == 1
    assert rig.failures("loop") == 1


# ---------------------------------------------------------------------------- stopping


@virtual_time
async def test_stop_drains_then_requeues_what_is_still_running() -> None:
    durations: dict[str, float] = {}

    async def body(session_id: str, head_seq: int) -> DriveResult:
        await asyncio.sleep(durations[session_id])
        return DriveResult(outcome="idle", seen_seq=head_seq)

    rig = Rig(body)
    quick = await rig.store.queue_session()
    slow = await rig.store.queue_session()
    durations.update({quick: 3, slow: 100})
    rig.start()
    await asyncio.sleep(1)

    late = await rig.store.queue_session()
    await rig.bus.notify_work()
    await rig.stop()

    # The quick drive ended within the grace period. The slow one was cancelled when the
    # period ran out and released from 0, so it is queued for another worker.
    assert now() == pytest.approx(1 + GRACE_S)
    assert rig.store.releases == [(quick, 2, False), (slow, 0, False)]
    assert rig.driver.cancelled == [slow]
    assert await rig.store.status(slow) == "queued"
    assert late not in rig.driver.driven
    assert await rig.store.claim("w2", lease_s=LEASE_S, limit=5) == [slow, late]


@virtual_time
async def test_stop_returns_as_soon_as_the_last_drive_ends() -> None:
    rig = Rig(works_for(2))
    await rig.store.queue_session()

    await rig.run_for(1)

    assert now() == pytest.approx(2)
    assert rig.driver.cancelled == []


@virtual_time
async def test_cancelling_run_requeues_running_drives_without_a_grace_period() -> None:
    rig = Rig(works_for(100))
    session = await rig.store.queue_session()
    rig.start()
    await asyncio.sleep(1)

    assert rig.task is not None
    rig.task.cancel()
    await asyncio.wait({rig.task})

    assert rig.task.cancelled()
    assert now() == pytest.approx(1)
    assert rig.store.releases == [(session, 0, False)]
    assert await rig.store.status(session) == "queued"

"""The worker loop: claim queued sessions, drive them, keep their leases alive, release them."""

from __future__ import annotations

import asyncio
import logging

from singletree.metrics import Metrics
from singletree.protocols import Bus, DriveResult, EventStore, NotFound, SessionDriver

_log = logging.getLogger(__name__)

_POLL_S = 1.0  # how long a missed wake-up or a crashed worker's expired lease can go unnoticed
_MAX_FAILURES = 5  # drives of one session that may raise in a row before it is parked


class Worker:
    """Drives up to `concurrency` leased sessions at a time until told to stop.

    The store's lease is the only coordination between workers. This one keeps a lease only
    while it heartbeats it, and stops driving a session the moment a heartbeat says the lease
    is gone, because another worker may already be writing to that session.
    """

    def __init__(
        self,
        store: EventStore,
        bus: Bus,
        engine: SessionDriver,
        *,
        worker_id: str,
        concurrency: int,
        lease_s: float,
        grace_s: float = 20.0,
        metrics: Metrics | None = None,
    ) -> None:
        """`grace_s` is how long `run` lets drives finish after `stop` before cancelling them.
        Whatever manages the process has to wait longer than that, and than the requests take
        that finish first, before it kills: `stop_grace_period` in deploy/docker-compose.yml."""
        self._store = store
        self._bus = bus
        self._engine = engine
        self._worker_id = worker_id
        self._concurrency = concurrency
        self._lease_s = lease_s
        self._grace_s = grace_s
        self._metrics = metrics or Metrics()
        self._tasks: set[asyncio.Task[None]] = set()  # one per claimed session, until settled
        self._driving: set[str] = set()  # sessions the engine is working on right now
        self._failures: dict[str, int] = {}  # session -> drives that raised in a row

    async def run(self, stop: asyncio.Event) -> None:
        """Serve until `stop` is set, then drain: running drives get the grace period, and
        what is still running after it is cancelled and re-queued for another worker.
        Cancelling `run` itself skips the grace period."""
        grace_s = 0.0
        try:
            await self._serve(stop)
            grace_s = self._grace_s
        finally:
            await self._drain(grace_s)

    async def _serve(self, stop: asyncio.Event) -> None:
        stopped = asyncio.create_task(stop.wait())
        try:
            while not stop.is_set():
                try:
                    await self._claim()
                    await self._wait_for_change(stopped)
                except Exception:
                    # The store or the bus failed, e.g. the database restarted. Sessions
                    # stay queued in the store, so keep serving and try again shortly.
                    _log.exception("worker loop failed", extra={"worker_id": self._worker_id})
                    self._metrics.worker_failures.labels("loop").inc()
                    await asyncio.wait({stopped}, timeout=_POLL_S)
        finally:
            stopped.cancel()

    async def _claim(self) -> None:
        free = self._concurrency - len(self._tasks)
        if free <= 0:
            return
        claimed = await self._store.claim(self._worker_id, lease_s=self._lease_s, limit=free)
        for session_id in claimed:
            if session_id in self._driving:
                # Our lease expired (heartbeats failed) and we claimed the session again.
                # The drive that is still running holds the new lease; a second drive
                # under the same worker id could not be told apart from it by the store.
                continue
            task = asyncio.create_task(self._run_session(session_id), name=f"drive:{session_id}")
            self._tasks.add(task)
            task.add_done_callback(self._task_ended)

    async def _wait_for_change(self, stopped: asyncio.Task[bool]) -> None:
        """Return when there may be something to claim: work was announced, a session task
        ended (capacity is free, and its session may have been re-queued), or the poll
        interval passed. Also returns on stop."""
        work = asyncio.create_task(self._bus.wait_work(_POLL_S))
        waits: set[asyncio.Task[object]] = {stopped, work, *self._tasks}
        try:
            await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            work.cancel()
        if work.done():
            work.result()  # a bus failure surfaces here, not as an unretrieved task error

    async def _run_session(self, session_id: str) -> None:
        """Drive one leased session, then settle its lease according to how the drive ended."""
        try:
            result = await self._drive(session_id)
        except asyncio.CancelledError:
            # Cancelled by the drain. From 0 the head is always ahead, so the session stays
            # queued and another worker resumes it.
            await self._release(session_id, seen_seq=0)
            raise
        except Exception as error:
            if isinstance(error, NotFound) and await self._was_deleted(session_id):
                return
            _log.exception("drive failed", extra=self._fields(session_id))
            self._metrics.worker_failures.labels("drive").inc()
            await self._release_failed(session_id)
        else:
            if result is None:
                # The session is another worker's now, or nobody's: nothing to release.
                if not await self._was_deleted(session_id):
                    _log.warning("lease lost, drive cancelled", extra=self._fields(session_id))
                return
            self._failures.pop(session_id, None)
            if result.outcome != "lost_lease":
                await self._release(
                    session_id, seen_seq=result.seen_seq, waiting=result.outcome == "waiting"
                )

    async def _was_deleted(self, session_id: str) -> bool:
        """Whether the session is gone. Then its drive has ended as it should, and is no
        failure: somebody deleted the session, or its tenant, while it was at work."""
        if await self._store.get_session(session_id) is not None:
            return False
        self._failures.pop(session_id, None)
        _log.info("session deleted while it was at work", extra=self._fields(session_id))
        return True

    async def _drive(self, session_id: str) -> DriveResult | None:
        """Run the engine on the session while a heartbeat keeps its lease alive. None means
        a heartbeat found the lease lost and the drive was cancelled."""
        this_task = asyncio.current_task()
        assert this_task is not None
        heartbeat = asyncio.create_task(self._heartbeat(session_id, this_task))
        self._driving.add(session_id)
        try:
            return await self._engine.drive(session_id, worker_id=self._worker_id)
        except asyncio.CancelledError:
            if heartbeat.done():  # it ends only by cancelling this drive
                return None
            raise
        finally:
            self._driving.discard(session_id)
            heartbeat.cancel()

    async def _heartbeat(self, session_id: str, drive: asyncio.Task[None]) -> None:
        """Extend the lease three times per lease period. Returns only when the lease is lost,
        after cancelling the drive."""
        while True:
            await asyncio.sleep(self._lease_s / 3)
            try:
                held = await self._store.heartbeat(
                    session_id, self._worker_id, lease_s=self._lease_s
                )
            except Exception:
                # The lease may still be ours. If the store stays down it expires, and the
                # drive's next append fails with LeaseLost.
                _log.exception("heartbeat failed", extra=self._fields(session_id))
                self._metrics.worker_failures.labels("heartbeat").inc()
                continue
            if not held:
                drive.cancel()
                return

    async def _release_failed(self, session_id: str) -> None:
        """Re-queue a session whose drive raised, unless it keeps failing: then park it as
        waiting at its current head, so it runs again only when new input arrives."""
        failures = self._failures.get(session_id, 0) + 1
        if failures < _MAX_FAILURES:
            self._failures[session_id] = failures
            await self._release(session_id, seen_seq=0)
            return
        del self._failures[session_id]
        record = await self._store.get_session(session_id)
        if record is None:
            return
        _log.error(
            "session poisoned: parked after %d failed drives in a row",
            _MAX_FAILURES,
            extra=self._fields(session_id),
        )
        self._metrics.sessions_poisoned.inc()
        await self._release(session_id, seen_seq=record.head_seq, waiting=True)

    async def _release(self, session_id: str, *, seen_seq: int, waiting: bool = False) -> None:
        await self._store.release(session_id, self._worker_id, seen_seq=seen_seq, waiting=waiting)

    def _task_ended(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            # The store failed while the lease was being settled. The lease expires by
            # itself and the session is claimed again.
            _log.error(
                "settling a session failed",
                exc_info=error,
                extra={"task": task.get_name(), "worker_id": self._worker_id},
            )
            self._metrics.worker_failures.labels("settle").inc()

    async def _drain(self, grace_s: float) -> None:
        if not self._tasks:
            return
        _, running = await asyncio.wait(self._tasks, timeout=grace_s)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def _fields(self, session_id: str) -> dict[str, str]:
        return {"session_id": session_id, "worker_id": self._worker_id}

"""Run bench tasks through a Runtime and record the facts of every attempt.

One attempt is one session: its workspace is seeded with the task's files, the prompt is posted
as a user message, the session is driven to the end of its run, and only then is the grader
copied into the sandbox and run. The runner acts as the session's worker (it claims, heartbeats
and releases the lease), so it must be the only worker on the runtime's store.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from typing import Literal

from pydantic import ConfigDict, Field

from singletree.bench.tasks import GRADE_COMMAND, GRADING_DIR, Task
from singletree.events import (
    ContextCompacted,
    Event,
    Frozen,
    GuardIntervened,
    ModelCompleted,
    RunCompleted,
    RunStatus,
    SessionConfig,
    UserMessage,
)
from singletree.ids import new_id
from singletree.protocols import DriveResult, Sandbox, SingletreeError
from singletree.runtime import Runtime

logger = logging.getLogger(__name__)

GRADER_TIMEOUT_S = 180.0
GRADER_OUTPUT_CHARS = 2000  # how much of the end of the grader's output a record keeps
DRIVE_GRACE_S = 120.0  # past its own time budget, a run gets this long to stop by itself


class BenchError(SingletreeError):
    """The bench could not measure an attempt, which is different from the attempt failing."""


class AttemptRecord(Frozen):
    """One line of the results file."""

    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=True)

    task: str
    repeat: int
    config: str  # the label of the configuration that ran
    passed: bool = Field(alias="pass")  # the grader's verdict on the workspace the run left
    run_status: RunStatus | Literal["incomplete"]  # incomplete: the run never ended by itself
    error_kind: str | None = None  # why a run that did not complete stopped, e.g. max_steps
    verified: bool | None
    steps: int
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    seconds: float  # from posting the prompt until the run stopped
    repaired_calls: int  # tool calls that ran after the harness fixed them
    invalid_calls: int  # tool calls that could not be run even after repair
    guards: dict[str, int]  # guard interventions by kind
    compactions: int
    grader_output: str = ""  # the end of what the grader printed, which says why it failed


AttemptSink = Callable[[AttemptRecord, Sequence[Event]], Awaitable[None]]


def summarise(
    task_id: str,
    repeat: int,
    label: str,
    events: Sequence[Event],
    *,
    passed: bool,
    seconds: float,
    grader_output: str = "",
) -> AttemptRecord:
    """Reduce an attempt's session log to its record."""
    steps = [event.data for event in events if isinstance(event.data, ModelCompleted)]
    calls = [call for step in steps for call in step.calls]
    guards = Counter(event.data.kind for event in events if isinstance(event.data, GuardIntervened))
    run = next(
        (event.data for event in reversed(events) if isinstance(event.data, RunCompleted)), None
    )
    return AttemptRecord(
        task=task_id,
        repeat=repeat,
        config=label,
        passed=passed,
        run_status=run.status if run else "incomplete",
        error_kind=run.error.kind if run and run.error else None,
        verified=run.verified if run else None,
        steps=run.steps if run else len(steps),
        prompt_tokens=sum(step.usage.prompt_tokens for step in steps),
        completion_tokens=sum(step.usage.completion_tokens for step in steps),
        cached_tokens=sum(step.usage.cached_tokens for step in steps),
        seconds=round(seconds, 3),
        repaired_calls=sum(1 for call in calls if call.repairs and call.invalid is None),
        invalid_calls=sum(1 for call in calls if call.invalid is not None),
        guards=dict(sorted(guards.items())),
        compactions=sum(1 for event in events if isinstance(event.data, ContextCompacted)),
        grader_output=grader_output,
    )


class _Attempts:
    def __init__(
        self,
        runtime: Runtime,
        config: SessionConfig,
        *,
        label: str,
        tenant_id: str,
        on_attempt: AttemptSink | None,
        monotonic: Callable[[], float],
    ) -> None:
        self._runtime = runtime
        self._config = config
        self._label = label
        self._tenant_id = tenant_id
        self._on_attempt = on_attempt
        self._monotonic = monotonic
        self._worker_id = new_id("bench")
        self._claiming = asyncio.Lock()

    async def run(self, task: Task, repeat: int) -> AttemptRecord:
        budgets = self._config.budgets.model_copy(
            update={
                "max_steps": task.spec.budget.max_steps,
                "max_seconds": task.spec.budget.max_seconds,
            }
        )
        seed = None if self._config.seed is None else self._config.seed + repeat
        config = self._config.model_copy(update={"budgets": budgets, "seed": seed})
        store, sandboxes = self._runtime.store, self._runtime.sandboxes
        session = await store.create_session(
            self._tenant_id, config, title=f"bench {task.id} #{repeat} {self._label}"
        )
        try:
            sandbox = await sandboxes.get(session.id, self._tenant_id)
            for path, data in task.workspace.items():
                await sandbox.write_file(path, data)
            message = UserMessage(
                message_id=new_id("msg"), text=task.spec.prompt, checks=task.spec.checks
            )
            started = self._monotonic()
            await self._drive(
                session.id, message, budgets.max_seconds + budgets.tool_timeout_s + DRIVE_GRACE_S
            )
            seconds = self._monotonic() - started
            events = await store.read(session.id)
            passed, grader_output = await self._grade(sandbox, task)
        finally:
            await sandboxes.destroy(session.id)
            await store.delete_session(session.id)
        record = summarise(
            task.id,
            repeat,
            self._label,
            events,
            passed=passed,
            seconds=seconds,
            grader_output=grader_output,
        )
        logger.info("attempt finished", extra={"attempt": record.model_dump(by_alias=True)})
        if self._on_attempt is not None:
            await self._on_attempt(record, events)
        return record

    async def _drive(self, session_id: str, message: UserMessage, timeout_s: float) -> None:
        """Post the prompt and work the session as its worker until the run stops.

        A run that outlives `timeout_s` is cancelled and left without `run.completed`.
        """
        store, lease_s = self._runtime.store, self._runtime.config.lease_s
        async with self._claiming:
            await store.append(session_id, [message], wake=True)
            claimed = await store.claim(self._worker_id, lease_s=lease_s, limit=1)
        if claimed != [session_id]:
            for other in claimed:
                await store.release(other, self._worker_id, seen_seq=0)
            raise BenchError(
                "the bench could not claim its own session: another worker is serving this "
                "store, or it holds queued sessions that are not the bench's"
            )
        drive = asyncio.create_task(
            self._runtime.engine.drive(session_id, worker_id=self._worker_id)
        )
        try:
            async with asyncio.timeout(timeout_s) as deadline:
                result = await self._heartbeat_until_done(drive, session_id)
            if result.outcome == "lost_lease":
                raise BenchError(f"session {session_id} was taken over by another worker")
        except TimeoutError:
            if not deadline.expired():
                raise
            logger.warning("run abandoned past its deadline", extra={"session_id": session_id})
        finally:
            if not drive.done():
                drive.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await drive
            # The bench posts nothing after the prompt, so the session is released at its
            # head: however the drive ended, nothing is left queued for a later claim.
            session = await store.get_session(session_id)
            await store.release(
                session_id, self._worker_id, seen_seq=session.head_seq if session else 0
            )

    async def _heartbeat_until_done(
        self, drive: asyncio.Task[DriveResult], session_id: str
    ) -> DriveResult:
        store, lease_s = self._runtime.store, self._runtime.config.lease_s
        while True:
            done, _ = await asyncio.wait({drive}, timeout=lease_s / 3)
            if done:
                return drive.result()
            if not await store.heartbeat(session_id, self._worker_id, lease_s=lease_s):
                raise BenchError(f"the lease on session {session_id} was lost")

    async def _grade(self, sandbox: Sandbox, task: Task) -> tuple[bool, str]:
        """Copy the grader in and run it. It was never in the workspace while the agent worked,
        and whatever the agent left at the grader's path is removed first. Returns the verdict
        and the end of what the grader printed."""
        cleared = await sandbox.exec(f"rm -rf {GRADING_DIR}", timeout_s=GRADER_TIMEOUT_S)
        if cleared.exit_code != 0:
            logger.warning(
                "the workspace does not let the grader in; the attempt fails",
                extra={"task": task.id, "stderr": cleared.stderr},
            )
            return False, cleared.stderr[-GRADER_OUTPUT_CHARS:]
        for path, data in task.grading.items():
            await sandbox.write_file(path, data)
        graded = await sandbox.exec(GRADE_COMMAND, timeout_s=GRADER_TIMEOUT_S)
        logger.debug(
            "graded",
            extra={"task": task.id, "exit_code": graded.exit_code, "stderr": graded.stderr},
        )
        printed = "\n".join(part for part in (graded.stdout.strip(), graded.stderr.strip()) if part)
        passed = graded.exit_code == 0 and not graded.timed_out
        return passed, printed[-GRADER_OUTPUT_CHARS:]


async def run_tasks(
    runtime: Runtime,
    tasks: Sequence[Task],
    config: SessionConfig,
    *,
    label: str,
    repeats: int,
    concurrency: int,
    on_attempt: AttemptSink | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    measured: Sequence[AttemptRecord] = (),
) -> list[AttemptRecord]:
    """Attempt every task `repeats` times under `config`, at most `concurrency` at once.

    Each task's own step and time budget replaces the one in `config`. When `config.seed` is
    set, repeat r runs with seed + r, so repeats differ while two configurations compared on
    the same task and repeat share their randomness. `on_attempt` gets each record and the
    session's log as soon as the attempt is graded. Records come back ordered by repeat, then
    by task as given.

    `measured` holds the records of an earlier run that was interrupted. A task and repeat it
    already has under this `label` is not attempted again: its record is returned as it is.

    An attempt that cannot be measured (the sandbox fails, the lease is lost) raises and stops
    the whole run: recording it as a failed attempt would bias the pass rate.
    """
    if repeats < 1 or concurrency < 1:
        raise ValueError("repeats and concurrency must be at least 1")
    if config.permission_mode == "ask":
        raise ValueError("the bench has nobody to approve tool calls: use auto or readonly")
    tenant = await runtime.store.create_tenant("bench")
    attempts = _Attempts(
        runtime,
        config,
        label=label,
        tenant_id=tenant.id,
        on_attempt=on_attempt,
        monotonic=monotonic,
    )
    limit = asyncio.Semaphore(concurrency)
    earlier = {
        (record.task, record.repeat): record for record in measured if record.config == label
    }

    async def attempt(task: Task, repeat: int) -> AttemptRecord:
        if (task.id, repeat) in earlier:
            return earlier[task.id, repeat]
        async with limit:
            return await attempts.run(task, repeat)

    async with asyncio.TaskGroup() as group:
        jobs = [
            group.create_task(attempt(task, repeat)) for repeat in range(repeats) for task in tasks
        ]
    return [job.result() for job in jobs]

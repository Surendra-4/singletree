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
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from statistics import median
from typing import Literal

from pydantic import ConfigDict, Field

from singletree.bench.tasks import GRADE_COMMAND, GRADING_DIR, Task
from singletree.deletion import delete_session
from singletree.events import (
    CheckCompleted,
    ContextCompacted,
    Event,
    Frozen,
    GuardIntervened,
    ModelCompleted,
    RunCompleted,
    RunStatus,
    SessionConfig,
    ToolCompleted,
    UserMessage,
)
from singletree.ids import new_id
from singletree.protocols import DriveResult, Sandbox, SandboxUnavailable, SingletreeError
from singletree.runtime import Runtime

logger = logging.getLogger(__name__)

GRADER_TIMEOUT_S = 180.0
GRADER_OUTPUT_CHARS = 2000  # how much of the end of the grader's output a record keeps
DRIVE_GRACE_S = 120.0  # past its own time budget, a run gets this long to stop by itself
RETRY_PAUSE_S = 600.0  # before inconclusive attempts are tried again, so a busy spell can pass

Inconclusive = Literal["sandbox", "no_model_step", "model_server", "wall_clock", "cancelled"]

# What a run can fail with that is its own doing: output nobody can use, calls that cannot be
# run, a prompt that outgrew the window, a request the server refuses as malformed. Any other
# error of a failed run is a fault of the model server or of the way to it.
_OWN_FAILURES = frozenset({"unusable_output", "repair_limit", "context_overflow", "bad_request"})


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
    sandbox_faults: int = 0  # operations that failed because no sandbox could be had
    ttft_ms: float | None = None  # the median over the steps, None when the log has no timings
    tokens_per_s: float | None = None  # speed of generation, over all steps together
    inconclusive: Inconclusive | None = None  # why the attempt does not count, None when it does


AttemptSink = Callable[[AttemptRecord, Sequence[Event]], Awaitable[None]]


def inconclusive_reason(record: AttemptRecord) -> Inconclusive | None:
    """Why this attempt says nothing about its configuration, or None when it does.

    An attempt is inconclusive when the machine decided how it ended and not the model. This is
    the one definition of that. It goes by what the session's log records and never by the
    grader: to drop the failures among such attempts and keep the passes would raise the rate.

    - `sandbox`: a tool call, a completion check, or the seeding or grading of the workspace
      failed because the sandbox was unavailable, or still busy after the engine's waits. The
      run may have gone on, but from there the model was answering a fault of the server.
    - `no_model_step`: no model call completed, however the run ended.
    - `model_server`: the run failed on the model server after the engine's retries: it was not
      reachable (`connection`), too slow (`timeout`), full (`queue_full`, `rate_limited`),
      broken (`server_error`, `bad_response`) or not set up (`config`, `unknown_model`). An
      error kind that is not known to be the run's own doing counts as one of these.
    - `wall_clock`: the run ended at `max_seconds`, or was abandoned past it (`incomplete`).
      Steps and tokens bound the work; on a shared machine time measures the neighbours.
    - `cancelled`: something outside the run stopped it.

    Every other end is the model's: a final answer, verified or not; a stall; the step or token
    budget used up; and a run that failed for one of `_OWN_FAILURES`.
    """
    if record.sandbox_faults > 0:
        return "sandbox"
    if record.steps == 0:
        return "no_model_step"
    if record.run_status == "failed" and record.error_kind not in _OWN_FAILURES:
        return "model_server"
    if record.run_status == "incomplete" or record.error_kind == "max_seconds":
        return "wall_clock"
    return "cancelled" if record.run_status == "cancelled" else None


def _judged(record: AttemptRecord) -> AttemptRecord:
    return record.model_copy(update={"inconclusive": inconclusive_reason(record)})


def read_attempt(line: str) -> AttemptRecord:
    """Read one line of a results file. A line from before the verdict was recorded is judged
    now, by the same rule."""
    record = AttemptRecord.model_validate_json(line)
    return record if "inconclusive" in record.model_fields_set else _judged(record)


def _sandbox_faults(events: Sequence[Event]) -> int:
    """Tool calls and completion checks that found no sandbox to run in. A check that never ran
    has no exit code and took no time; one that timed out or was killed took some."""
    return sum(
        1
        for event in events
        if (
            isinstance(event.data, ToolCompleted)
            and event.data.error is not None
            and event.data.error.kind == "sandbox_unavailable"
        )
        or (
            isinstance(event.data, CheckCompleted)
            and event.data.exit_code is None
            and event.data.duration_ms == 0
        )
    )


def _ttft_ms(steps: Sequence[ModelCompleted]) -> float | None:
    waits = [step.timing.ttft_ms for step in steps if step.timing.ttft_ms is not None]
    return round(median(waits), 1) if waits else None


def _tokens_per_s(steps: Sequence[ModelCompleted]) -> float | None:
    """The tokens after each step's first, over the time they took."""
    tokens, elapsed_ms = 0, 0.0
    for step in steps:
        if step.timing.ttft_ms is not None and step.usage.completion_tokens > 1:
            tokens += step.usage.completion_tokens - 1
            elapsed_ms += step.timing.total_ms - step.timing.ttft_ms
    return round(1000 * tokens / elapsed_ms, 2) if elapsed_ms > 0 else None


def summarise(
    task_id: str,
    repeat: int,
    label: str,
    events: Sequence[Event],
    *,
    passed: bool,
    seconds: float,
    grader_output: str = "",
    sandbox_faults: int = 0,
) -> AttemptRecord:
    """Reduce an attempt's session log to its record. `sandbox_faults` counts the operations of
    the bench itself that found no sandbox; the log knows only those of the run."""
    steps = [event.data for event in events if isinstance(event.data, ModelCompleted)]
    calls = [call for step in steps for call in step.calls]
    guards = Counter(event.data.kind for event in events if isinstance(event.data, GuardIntervened))
    run = next(
        (event.data for event in reversed(events) if isinstance(event.data, RunCompleted)), None
    )
    record = AttemptRecord(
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
        sandbox_faults=sandbox_faults + _sandbox_faults(events),
        ttft_ms=_ttft_ms(steps),
        tokens_per_s=_tokens_per_s(steps),
    )
    return _judged(record)


@dataclass(frozen=True, slots=True)
class PlannedAttempt:
    label: str  # of the configuration
    task: Task
    repeat: int

    @property
    def key(self) -> tuple[str, str, int]:
        return self.label, self.task.id, self.repeat

    @property
    def block(self) -> tuple[int, str]:
        return self.repeat, self.task.id


def schedule(
    tasks: Sequence[Task], labels: Sequence[str], *, repeats: int, seed: int
) -> list[PlannedAttempt]:
    """Every attempt of a run, in the order it is started. This is the one place that orders
    the work.

    The load of a shared machine drifts over the hours a run takes. So the attempts that are
    compared run next to each other: one block per repeat and task, with every configuration
    in it once. The order inside a block is shuffled, so that no configuration always runs
    first. It depends on nothing but the seed, the block and the labels, so an interrupted run
    that is resumed goes on in the same order.
    """
    plan = []
    for repeat in range(repeats):
        for task in tasks:
            shuffled = random.Random(f"{seed}/{repeat}/{task.id}")  # noqa: S311 - not security
            order = shuffled.sample(labels, k=len(labels))
            plan += [PlannedAttempt(label=label, task=task, repeat=repeat) for label in order]
    return plan


class _Attempts:
    def __init__(
        self,
        runtime: Runtime,
        configs: Mapping[str, SessionConfig],
        *,
        tenant_id: str,
        on_attempt: AttemptSink | None,
        monotonic: Callable[[], float],
        budget: Mapping[str, float],
        grade: bool,
    ) -> None:
        self._runtime = runtime
        self._configs = configs
        self._tenant_id = tenant_id
        self._on_attempt = on_attempt
        self._monotonic = monotonic
        self._budget = budget
        self._grade_in_place = grade
        self._worker_id = new_id("bench")
        self._claiming = asyncio.Lock()

    async def run(self, planned: PlannedAttempt) -> AttemptRecord:
        label, task, repeat = planned.label, planned.task, planned.repeat
        base = self._configs[label]
        budgets = base.budgets.model_copy(
            update={
                "max_steps": task.spec.budget.max_steps,
                "max_seconds": task.spec.budget.max_seconds,
                **self._budget,
            }
        )
        seed = None if base.seed is None else base.seed + repeat
        config = base.model_copy(update={"budgets": budgets, "seed": seed})
        store, sandboxes = self._runtime.store, self._runtime.sandboxes
        session = await store.create_session(
            self._tenant_id, config, title=f"bench {task.id} #{repeat} {label}"
        )
        passed, grader_output, seconds, sandbox_faults = False, "", 0.0, 0
        try:
            try:
                sandbox = await sandboxes.get(session.id, self._tenant_id)
                for path, data in task.workspace.items():
                    await sandbox.write_file(path, data)
                message = UserMessage(
                    message_id=new_id("msg"), text=task.spec.prompt, checks=task.spec.checks
                )
                limit_s = budgets.max_seconds + budgets.tool_timeout_s + DRIVE_GRACE_S
                started = self._monotonic()
                await self._drive(session.id, message, limit_s)
                seconds = self._monotonic() - started
                if self._grade_in_place:
                    passed, grader_output = await self._grade(sandbox, task)
            except SandboxUnavailable as error:
                logger.warning(
                    "no sandbox to seed or grade an attempt in",
                    extra={"task": task.id, "repeat": repeat, "config": label},
                    exc_info=True,
                )
                sandbox_faults, grader_output = 1, str(error)[-GRADER_OUTPUT_CHARS:]
            events = await store.read(session.id)
        finally:
            if self._grade_in_place:
                await delete_session(store, sandboxes, session.id)
        record = summarise(
            task.id,
            repeat,
            label,
            events,
            passed=passed,
            seconds=seconds,
            grader_output=grader_output,
            sandbox_faults=sandbox_faults,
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


# Gets the record that counts for every attempt made so far, each time a block is finished. A run
# that is stopped still waits for this to be done for every block it finished.
BlockSink = Callable[[Sequence[AttemptRecord]], Awaitable[None]]


async def run_tasks(
    runtime: Runtime,
    tasks: Sequence[Task],
    configs: Mapping[str, SessionConfig],
    *,
    repeats: int,
    concurrency: int,
    seed: int = 0,
    retries: int = 0,
    on_attempt: AttemptSink | None = None,
    on_block: BlockSink | None = None,
    measured: Sequence[AttemptRecord] = (),
    monotonic: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    budget: Mapping[str, float] | None = None,
    grade: bool = True,
) -> list[AttemptRecord]:
    """Attempt every task `repeats` times under each of `configs`, which are keyed by label.

    Attempts start in the order `schedule` gives for `seed`, at most `concurrency` at once, so
    the attempts of one block overlap or follow each other. Each task's own step and time
    budget replaces the one in its config, and `budget` (fields of `Budgets`) replaces both.
    When a config's `seed` is set, repeat r runs with that seed + r, so repeats differ while
    two configurations compared on the same task and repeat share their randomness.

    Without `grade` nothing is graded and no attempt's session or workspace is removed: each
    workspace is left under the sandbox root as the run left it, for a grader outside the
    bench, and every record says it did not pass.

    An inconclusive attempt is made again once all the others have been through, up to
    `retries` times, after a pause of `RETRY_PAUSE_S` each time. Every try is a record of its
    own and the last one counts. `measured` holds the records an interrupted run left, oldest
    first: an attempt whose last record there is conclusive is not made again.

    `on_attempt` gets each record and the session's log as soon as the attempt is graded.
    Returned is the record that counts for each attempt, in the order of the schedule.

    A lost lease, or a sandbox that cannot be removed after its attempt, raises and stops the
    whole run: the bench is then not alone on its store or would leave containers behind.
    """
    if repeats < 1 or concurrency < 1:
        raise ValueError("repeats and concurrency must be at least 1")
    if retries < 0:
        raise ValueError("retries cannot be negative")
    if any(config.permission_mode == "ask" for config in configs.values()):
        raise ValueError("the bench has nobody to approve tool calls: use auto or readonly")
    tenant = await runtime.store.create_tenant("bench")
    attempts = _Attempts(
        runtime,
        configs,
        tenant_id=tenant.id,
        on_attempt=on_attempt,
        monotonic=monotonic,
        budget=budget or {},
        grade=grade,
    )
    plan = schedule(tasks, list(configs), repeats=repeats, seed=seed)
    latest = {(record.config, record.task, record.repeat): record for record in measured}
    limit, reporting = asyncio.Semaphore(concurrency), asyncio.Lock()

    def counting() -> list[AttemptRecord]:
        return [latest[planned.key] for planned in plan if planned.key in latest]

    async def report(sink: BlockSink) -> None:
        async with reporting:
            await sink(counting())

    async def make(due: Sequence[PlannedAttempt]) -> None:
        left = Counter(planned.block for planned in due)

        async def attempt(planned: PlannedAttempt) -> None:
            async with limit:  # first come, first served: attempts start in the order of `due`
                latest[planned.key] = await attempts.run(planned)
            left[planned.block] -= 1
            if on_block is not None and left[planned.block] == 0:
                # A stop must not cost a finished block its report, which may still be waiting
                # for the one before it, or for a thread.
                reported = asyncio.create_task(report(on_block))
                try:
                    await asyncio.shield(reported)
                except asyncio.CancelledError:
                    await reported
                    raise

        async with asyncio.TaskGroup() as group:
            for planned in due:
                group.create_task(attempt(planned))

    for tries in range(retries + 1):
        due = [
            planned
            for planned in plan
            if planned.key not in latest or latest[planned.key].inconclusive is not None
        ]
        if not due:
            break
        if tries > 0:
            logger.info(
                "inconclusive attempts are tried again after a pause",
                extra={"attempts": len(due), "retry": tries, "pause_s": RETRY_PAUSE_S},
            )
            await sleep(RETRY_PAUSE_S)
        await make(due)
    return counting()

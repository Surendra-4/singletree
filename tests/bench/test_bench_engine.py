"""The bench over the real engine: what ends a model that never stops, and how the engine's own
faults are judged. Only the model's steps are scripted, and the clock stands still."""

from __future__ import annotations

import dataclasses
import itertools
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn

import pytest
from bench_fakes import fake_runtime, micro_suite

from singletree.bench.runner import AttemptRecord, run_tasks
from singletree.bench.tasks import GRADING_DIR, Task, load_suite
from singletree.config import EndpointConfig
from singletree.engine import Engine
from singletree.events import Budgets, Features, ProposedCall, SessionConfig, ToolCall, Usage
from singletree.ids import new_id
from singletree.mcpclient import McpManager
from singletree.protocols import EngineDeps, ModelError, QueueFull, Step, TranscriptItem
from singletree.runtime import Runtime
from singletree.store.memory import MemoryStore
from singletree.testing import NullModelClient, ScriptedStepRunner, StaticModels

REAL_SUITE = Path(__file__).resolve().parents[2] / "bench"
T0 = datetime(2026, 1, 1, tzinfo=UTC)
ScriptedStep = Step | Callable[[Sequence[TranscriptItem]], Step]


async def no_sleep(seconds: float) -> None:
    return None


def engine_runtime(root: Path, tasks: Sequence[Task], steps: ScriptedStepRunner) -> Runtime:
    runtime, _ = fake_runtime(root, tasks, store=MemoryStore(now=lambda: T0))
    # On a clock that stands still only a window of no length ever passes.
    endpoint = EndpointConfig(name="default", base_url="", model="test", retry_window_s=0)
    deps = EngineDeps(
        store=runtime.store,
        bus=runtime.bus,
        models=StaticModels({"default": (endpoint, NullModelClient())}),
        scheduler=runtime.scheduler,
        sandboxes=runtime.sandboxes,
        tools=runtime.tools,
        steps=steps,
        new_id=new_id,
        now=lambda: T0,
        monotonic=lambda: 0.0,
        source=McpManager(()),
    )
    return dataclasses.replace(runtime, engine=Engine(deps, sleep=no_sleep))


def something_new(tokens: int = 0) -> Callable[[Sequence[TranscriptItem]], Step]:
    """A model that calls a tool in every step and never makes the same call twice."""
    numbers = itertools.count()

    def step(transcript: Sequence[TranscriptItem]) -> Step:
        number = next(numbers)
        call = ToolCall(call_id=new_id("call"), name="run", args={"command": f"echo {number}"})
        return Step(calls=(ProposedCall(call=call),), usage=Usage(completion_tokens=tokens))

    return step


def failing(error: Exception) -> Callable[[Sequence[TranscriptItem]], NoReturn]:
    def step(transcript: Sequence[TranscriptItem]) -> NoReturn:
        raise error

    return step


async def one_attempt(tmp_path: Path, steps: Sequence[ScriptedStep]) -> AttemptRecord:
    tasks = micro_suite(tmp_path / "suite", 1)
    runtime = engine_runtime(tmp_path, tasks, ScriptedStepRunner(steps))
    (record,) = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1)
    return record


async def test_steps_end_a_looping_model_in_every_task_of_the_suite_without_the_clock(
    tmp_path: Path,
) -> None:
    ungraded = {f"{GRADING_DIR}/grader/grade.sh": b"exit 1\n"}
    tasks = [dataclasses.replace(task, grading=ungraded) for task in load_suite(REAL_SUITE)]
    allowed = {task.id: task.spec.budget.max_steps for task in tasks}
    steps = ScriptedStepRunner([something_new()] * sum(allowed.values()))
    runtime = engine_runtime(tmp_path, tasks, steps)
    config = SessionConfig(features=Features(stall_guard=False))

    records = await run_tasks(runtime, tasks, {"x": config}, repeats=1, concurrency=4)

    assert {record.task: record.steps for record in records} == allowed
    assert max(allowed.values()) <= 25
    ends = {(r.run_status, r.error_kind, r.inconclusive) for r in records}
    assert ends == {("budget_exhausted", "max_steps", None)}


async def test_tokens_end_a_model_that_writes_a_lot_without_the_clock(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 1)
    runtime = engine_runtime(tmp_path, tasks, ScriptedStepRunner([something_new(600)] * 2))
    config = SessionConfig(budgets=Budgets(max_tokens=1000))

    (record,) = await run_tasks(runtime, tasks, {"x": config}, repeats=1, concurrency=1)

    assert (record.run_status, record.error_kind) == ("budget_exhausted", "max_tokens")
    assert (record.steps, record.inconclusive) == (2, None)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ModelError("connection", "down", retryable=True), "model_server"),
        (ModelError("timeout", "slow", retryable=True), "model_server"),
        (ModelError("server_error", "broken", retryable=True), "model_server"),
        (ModelError("rate_limited", "later", retryable=True), "model_server"),
        (ModelError("bad_response", "cut", retryable=True), "model_server"),
        (QueueFull(1.0), "model_server"),
        (ModelError("bad_request", "no such schema", retryable=False), None),
        (ModelError("context_overflow", "too long", retryable=False), None),
    ],
    ids=lambda value: getattr(value, "kind", None),
)
async def test_a_model_server_that_goes_away_mid_run_makes_the_attempt_inconclusive(
    tmp_path: Path, error: Exception, reason: str | None
) -> None:
    record = await one_attempt(tmp_path, [something_new(), *[failing(error)] * 4])
    assert (record.run_status, record.steps, record.inconclusive) == ("failed", 1, reason)


async def test_a_fault_the_retries_got_over_leaves_the_attempt_conclusive(tmp_path: Path) -> None:
    down = failing(ModelError("connection", "down", retryable=True))
    record = await one_attempt(tmp_path, [down, down, down, *[Step(text="Done.")] * 3])
    assert (record.run_status, record.inconclusive) == ("completed", None)


async def test_a_model_that_says_nothing_usable_fails_by_itself(tmp_path: Path) -> None:
    record = await one_attempt(tmp_path, [Step()] * 3)
    assert (record.run_status, record.error_kind) == ("failed", "unusable_output")
    assert record.inconclusive is None


async def test_a_model_server_that_never_answers_leaves_no_model_step(tmp_path: Path) -> None:
    slow = failing(ModelError("timeout", "slow", retryable=True))
    record = await one_attempt(tmp_path, [slow] * 4)
    assert (record.run_status, record.error_kind, record.steps) == ("failed", "timeout", 0)
    assert record.inconclusive == "no_model_step"

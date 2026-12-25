"""The runner seeds, drives, grades and records attempts through the Runtime contracts."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from bench_fakes import EXPECTED_COUNTS, DirSandbox, fake_runtime, micro_suite

from singletree.bench import runner
from singletree.bench.runner import AttemptRecord, BenchError, run_tasks, summarise
from singletree.bench.tasks import GRADING_DIR, Task, load_suite
from singletree.events import (
    Budgets,
    ErrorInfo,
    Event,
    RunCompleted,
    SessionConfig,
    UserMessage,
)
from singletree.store.memory import MemoryStore

REAL_SUITE = Path(__file__).resolve().parents[2] / "bench"


@pytest.fixture
def tasks(tmp_path: Path) -> list[Task]:
    return micro_suite(tmp_path / "suite", 2)


def only_t0(task: Task, config: SessionConfig) -> bool:
    return task.id == "t0"


async def test_records_one_line_per_attempt_with_what_the_log_says(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, _ = fake_runtime(tmp_path, tasks, solves=only_t0)
    ticks = iter(range(0, 1000, 5))

    records = await run_tasks(
        runtime,
        tasks,
        SessionConfig(seed=7),
        label="baseline",
        repeats=2,
        concurrency=1,
        monotonic=lambda: float(next(ticks)),
    )

    assert [(r.task, r.repeat, r.passed) for r in records] == [
        ("t0", 0, True),
        ("t1", 0, False),
        ("t0", 1, True),
        ("t1", 1, False),
    ]
    assert json.loads(records[0].model_dump_json(by_alias=True)) == {
        "task": "t0",
        "repeat": 0,
        "config": "baseline",
        "pass": True,
        "run_status": "completed",
        "error_kind": None,
        "verified": True,
        "seconds": 5.0,
        "grader_output": "",
        **EXPECTED_COUNTS,
    }
    assert (
        AttemptRecord.model_validate_json(records[0].model_dump_json(by_alias=True)) == records[0]
    )


async def test_a_record_keeps_what_the_grader_printed(tmp_path: Path, tasks: list[Task]) -> None:
    script = b"echo expected 1 line, found 0; echo see answer.txt >&2; exit 1\n"
    tasks[1].grading[f"{GRADING_DIR}/grader/grade.sh"] = script
    runtime, _ = fake_runtime(tmp_path, tasks)

    records = await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=1)

    assert [(r.passed, r.grader_output) for r in records] == [
        (True, ""),
        (False, "expected 1 line, found 0\nsee answer.txt"),
    ]


def test_a_record_says_why_a_run_stopped_short() -> None:
    out_of_steps = RunCompleted(
        run_id="run_1",
        status="budget_exhausted",
        steps=12,
        error=ErrorInfo(kind="max_steps", message="The run used all 12 steps."),
    )
    events = [Event(session_id="s", seq=1, ts=datetime(2026, 1, 1, tzinfo=UTC), data=out_of_steps)]

    record = summarise("t0", 0, "baseline", events, passed=False, seconds=3.0)

    assert (record.run_status, record.error_kind, record.steps) == (
        "budget_exhausted",
        "max_steps",
        12,
    )


async def test_session_gets_the_task_budget_a_seed_per_repeat_and_the_prompt_with_checks(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    config = SessionConfig(seed=7, budgets=Budgets(max_steps=99, max_tokens=5000))

    await run_tasks(runtime, tasks, config, label="x", repeats=2, concurrency=1)

    seen = [(c.budgets.max_steps, c.budgets.max_seconds, c.seed) for _, c, _ in driver.seen]
    assert seen == [(10, 100, 7), (11, 101, 7), (10, 100, 8), (11, 101, 8)]
    assert {c.budgets.max_tokens for _, c, _ in driver.seen} == {5000}
    _, _, message = driver.seen[1]
    assert message.text == tasks[1].spec.prompt
    assert message.checks == tasks[1].spec.checks
    assert [check.command for check in message.checks] == ["test -s answer.txt"]


async def test_an_unseeded_config_stays_unseeded(tmp_path: Path, tasks: list[Task]) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=2, concurrency=2)
    assert {config.seed for _, config, _ in driver.seen} == {None}


async def test_sandboxes_and_sessions_are_cleaned_up_and_the_sink_gets_the_log(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    received: list[tuple[AttemptRecord, Sequence[Event]]] = []

    async def sink(record: AttemptRecord, events: Sequence[Event]) -> None:
        received.append((record, events))

    records = await run_tasks(
        runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=2, on_attempt=sink
    )

    session_ids = [session_id for session_id, _, _ in driver.seen]
    assert sorted(runtime.sandboxes.destroyed) == sorted(session_ids)
    assert [await runtime.store.get_session(session_id) for session_id in session_ids] == [None] * 2
    assert sorted(record.task for record, _ in received) == ["t0", "t1"]
    assert {record.task: record for record, _ in received} == {r.task: r for r in records}
    for _, events in received:
        assert [event.seq for event in events] == list(range(1, len(events) + 1))
        assert isinstance(events[1].data, UserMessage)
        assert isinstance(events[-1].data, RunCompleted)


async def test_a_grader_the_agent_planted_is_replaced(tmp_path: Path, tasks: list[Task]) -> None:
    async def plant(sandbox: DirSandbox) -> None:
        await sandbox.write_file(f"{GRADING_DIR}/grader/grade.sh", b"exit 0\n")
        await sandbox.write_file(f"{GRADING_DIR}/grader/extra.sh", b"exit 0\n")

    runtime, _ = fake_runtime(tmp_path, tasks, solves=only_t0, before_end=plant)
    records = await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=1)
    assert [record.passed for record in records] == [True, False]


async def test_a_workspace_that_blocks_the_grader_fails_the_attempt(
    tmp_path: Path, tasks: list[Task]
) -> None:
    async def block(sandbox: DirSandbox) -> None:
        await sandbox.write_file(f"{GRADING_DIR}/keep", b"")
        await sandbox.exec("chmod a-w .singletree/bench", timeout_s=10)

    runtime, _ = fake_runtime(tmp_path, tasks[:1], before_end=block)
    try:
        records = await run_tasks(
            runtime, tasks[:1], SessionConfig(), label="x", repeats=1, concurrency=1
        )
    finally:
        for path in (tmp_path / "sandboxes").glob("*/.singletree/bench"):
            path.chmod(0o755)
    assert [record.passed for record in records] == [False]


async def test_attempts_an_interrupted_run_measured_are_kept_and_not_run_again(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    first = await run_tasks(
        runtime, tasks[:1], SessionConfig(), label="x", repeats=1, concurrency=1
    )
    other_label = [first[0].model_copy(update={"config": "y", "task": "t1"})]

    records = await run_tasks(
        runtime,
        tasks,
        SessionConfig(),
        label="x",
        repeats=2,
        concurrency=1,
        measured=[*first, *other_label],
    )

    assert [(r.task, r.repeat) for r in records] == [("t0", 0), ("t1", 0), ("t0", 1), ("t1", 1)]
    assert records[0] is first[0]
    prompts = {task.spec.prompt: task.id for task in tasks}
    assert [prompts[message.text] for _, _, message in driver.seen] == ["t0", "t1", "t0", "t1"]


async def test_no_more_attempts_run_at_once_than_the_limit(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 3)
    runtime, driver = fake_runtime(tmp_path, tasks, work_s=0.02)
    records = await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=2, concurrency=2)
    assert len(records) == 6
    assert driver.peak == 2


async def test_a_run_that_never_ends_is_incomplete_but_still_graded(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, _ = fake_runtime(tmp_path, tasks, solves=only_t0, finish=False)
    records = await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=1)
    assert [(r.run_status, r.verified, r.steps, r.passed) for r in records] == [
        ("incomplete", None, 2, True),
        ("incomplete", None, 2, False),
    ]


async def test_a_run_past_its_deadline_is_cancelled_and_recorded(
    tmp_path: Path, tasks: list[Task], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = SessionConfig(budgets=Budgets(tool_timeout_s=0.01))
    monkeypatch.setattr(runner, "DRIVE_GRACE_S", 0.02 - tasks[0].spec.budget.max_seconds)
    runtime, driver = fake_runtime(tmp_path, tasks[:1], work_s=30)

    records = await run_tasks(runtime, tasks[:1], config, label="x", repeats=1, concurrency=1)

    assert driver.cancelled == 1
    assert [(r.run_status, r.steps, r.passed) for r in records] == [("incomplete", 0, False)]
    assert await runtime.store.claim("other", lease_s=1) == []


class CountingStore(MemoryStore):
    def __init__(self, *, keep_lease: bool) -> None:
        super().__init__()
        self.heartbeats = 0
        self._keep_lease = keep_lease

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        self.heartbeats += 1
        return self._keep_lease and await super().heartbeat(session_id, worker_id, lease_s=lease_s)


async def test_the_lease_is_kept_alive_while_the_run_works(
    tmp_path: Path, tasks: list[Task]
) -> None:
    store = CountingStore(keep_lease=True)
    runtime, _ = fake_runtime(tmp_path, tasks[:1], store=store, lease_s=0.03, work_s=0.045)
    records = await run_tasks(
        runtime, tasks[:1], SessionConfig(), label="x", repeats=1, concurrency=1
    )
    assert store.heartbeats >= 2
    assert records[0].passed


async def test_a_lost_lease_stops_the_bench(tmp_path: Path, tasks: list[Task]) -> None:
    store = CountingStore(keep_lease=False)
    runtime, driver = fake_runtime(tmp_path, tasks, store=store, lease_s=0.03, work_s=30)
    with pytest.raises(ExceptionGroup) as caught:
        await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=2)
    assert caught.group_contains(BenchError, match="lease")
    assert driver.cancelled == 2
    assert len(runtime.sandboxes.destroyed) == 2


async def test_a_store_with_someone_elses_queued_session_stops_the_bench(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    tenant = await runtime.store.create_tenant("someone else")
    foreign = await runtime.store.create_session(tenant.id, SessionConfig())
    await runtime.store.append(foreign.id, [UserMessage(message_id="m", text="hi")], wake=True)

    with pytest.raises(ExceptionGroup) as caught:
        await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=1)

    assert caught.group_contains(BenchError, match="another worker")
    assert driver.seen == []
    still_there = await runtime.store.get_session(foreign.id)
    assert still_there is not None
    assert still_there.status == "queued"


@pytest.mark.parametrize(
    ("config", "repeats", "concurrency"),
    [
        (SessionConfig(permission_mode="ask"), 1, 1),
        (SessionConfig(), 0, 1),
        (SessionConfig(), 1, 0),
    ],
)
async def test_unusable_settings_are_refused_before_anything_runs(
    tmp_path: Path, tasks: list[Task], config: SessionConfig, repeats: int, concurrency: int
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    with pytest.raises(ValueError, match=r"at least 1|approve"):
        await run_tasks(runtime, tasks, config, label="x", repeats=repeats, concurrency=concurrency)
    assert driver.seen == []


async def test_tasks_of_the_real_suite_are_graded_the_same_way(tmp_path: Path) -> None:
    tasks = load_suite(REAL_SUITE, only=["edit-slugify", "ground-config-env", "shell-conf-archive"])

    def all_but_the_archive(task: Task, config: SessionConfig) -> bool:
        return task.id != "shell-conf-archive"

    runtime, _ = fake_runtime(tmp_path, tasks, solves=all_but_the_archive)
    records = await run_tasks(runtime, tasks, SessionConfig(), label="x", repeats=1, concurrency=3)
    assert {record.task: record.passed for record in records} == {
        "edit-slugify": True,
        "ground-config-env": True,
        "shell-conf-archive": False,
    }

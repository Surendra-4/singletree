"""The runner seeds, drives, grades and records attempts through the Runtime contracts."""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from bench_fakes import (
    EXPECTED_COUNTS,
    DirSandbox,
    ScriptedDriver,
    fake_runtime,
    micro_suite,
)

from singletree.bench import runner
from singletree.bench.runner import (
    AttemptRecord,
    BenchError,
    inconclusive_reason,
    read_attempt,
    run_tasks,
    schedule,
    summarise,
)
from singletree.bench.tasks import GRADE_COMMAND, GRADING_DIR, Task, load_suite
from singletree.events import (
    Budgets,
    CheckCompleted,
    ErrorInfo,
    Event,
    EventData,
    Features,
    ModelCompleted,
    RunCompleted,
    SessionConfig,
    ToolCompleted,
    UserMessage,
)
from singletree.protocols import SandboxBusy, SandboxUnavailable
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
        {"baseline": SessionConfig(seed=7)},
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
        "sandbox_faults": 0,
        "inconclusive": None,
        **EXPECTED_COUNTS,
    }
    assert (
        AttemptRecord.model_validate_json(records[0].model_dump_json(by_alias=True)) == records[0]
    )


async def test_a_record_keeps_what_the_grader_printed(tmp_path: Path, tasks: list[Task]) -> None:
    script = b"echo expected 1 line, found 0; echo see answer.txt >&2; exit 1\n"
    tasks[1].grading[f"{GRADING_DIR}/grader/grade.sh"] = script
    runtime, _ = fake_runtime(tmp_path, tasks)

    records = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1)

    assert [(r.passed, r.grader_output) for r in records] == [
        (True, ""),
        (False, "expected 1 line, found 0\nsee answer.txt"),
    ]


def log(*datas: EventData) -> list[Event]:
    ts = datetime(2026, 1, 1, tzinfo=UTC)
    return [Event(session_id="s", seq=seq, ts=ts, data=data) for seq, data in enumerate(datas, 1)]


def ended(status: str, error_kind: str | None = None, *, steps: int = 3) -> RunCompleted:
    error = None if error_kind is None else ErrorInfo(kind=error_kind, message="")
    return RunCompleted.model_validate(
        {"run_id": "run_1", "status": status, "steps": steps, "error": error}
    )


def test_a_record_says_why_a_run_stopped_short() -> None:
    out_of_steps = ended("budget_exhausted", "max_steps", steps=12)

    record = summarise("t0", 0, "baseline", log(out_of_steps), passed=False, seconds=3.0)

    assert (record.run_status, record.error_kind, record.steps) == (
        "budget_exhausted",
        "max_steps",
        12,
    )


@pytest.mark.parametrize(
    ("end", "reason"),
    [
        (ended("completed"), None),
        (ended("stalled", "stalled"), None),
        (ended("budget_exhausted", "max_steps"), None),
        (ended("budget_exhausted", "max_tokens"), None),
        (ended("failed", "unusable_output"), None),
        (ended("failed", "repair_limit"), None),
        (ended("failed", "context_overflow"), None),
        (ended("failed", "bad_request"), None),
        (ended("budget_exhausted", "max_seconds"), "wall_clock"),
        (ended("cancelled"), "cancelled"),
        *[
            (ended("failed", kind), "model_server")
            for kind in (
                "connection",
                "timeout",
                "server_error",
                "bad_response",
                "rate_limited",
                "queue_full",
                "config",
                "unknown_model",
                "interrupted",
                "a_kind_added_later",
            )
        ],
        (ended("budget_exhausted", "max_seconds", steps=0), "no_model_step"),
        (ended("failed", "connection", steps=0), "no_model_step"),
        (ended("completed", steps=0), "no_model_step"),
    ],
    ids=lambda value: (
        f"{value.status}-{value.error and value.error.kind}-{value.steps}"
        if isinstance(value, RunCompleted)
        else None
    ),
)
@pytest.mark.parametrize("passed", [False, True])
def test_every_end_of_a_run_is_the_models_or_the_machines_whatever_the_grader_says(
    end: RunCompleted, reason: str | None, passed: bool
) -> None:
    record = summarise("t0", 0, "x", log(end), passed=passed, seconds=1.0)
    assert record.inconclusive == reason
    assert record.passed is passed


def test_a_run_that_was_abandoned_is_inconclusive() -> None:
    spoke = summarise("t0", 0, "x", log(ModelCompleted(call_id="c1")), passed=False, seconds=1.0)
    assert (spoke.run_status, spoke.inconclusive) == ("incomplete", "wall_clock")
    silent = summarise("t0", 0, "x", [], passed=False, seconds=1.0)
    assert (silent.run_status, silent.inconclusive) == ("incomplete", "no_model_step")


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (
            ToolCompleted(
                call_id="t1", ok=False, error=ErrorInfo(kind="sandbox_unavailable", message="")
            ),
            "sandbox",
        ),
        (CheckCompleted(name="tests", ok=False, output="no sandbox"), "sandbox"),
        (ToolCompleted(call_id="t1", ok=False, error=ErrorInfo(kind="timeout", message="")), None),
        (CheckCompleted(name="tests", ok=False, exit_code=1), None),
        (CheckCompleted(name="tests", ok=False, duration_ms=120_000), None),  # timed out
    ],
    ids=["tool-no-sandbox", "check-no-sandbox", "tool-timeout", "check-failed", "check-timeout"],
)
def test_a_sandbox_that_was_not_there_for_the_run_makes_it_inconclusive(
    data: EventData, reason: str | None
) -> None:
    record = summarise("t0", 0, "x", log(data, ended("completed")), passed=True, seconds=1.0)
    assert record.inconclusive == reason
    assert record.sandbox_faults == (0 if reason is None else 1)


def test_a_line_from_before_the_verdict_was_recorded_is_judged_when_read() -> None:
    timed_out = ended("budget_exhausted", "max_seconds")
    record = summarise("t0", 0, "x", log(timed_out), passed=False, seconds=600.0)
    line = json.loads(record.model_dump_json(by_alias=True))
    assert line["inconclusive"] == "wall_clock"
    assert read_attempt(json.dumps(line)) == record

    for field in ("inconclusive", "sandbox_faults"):
        del line[field]
    old = read_attempt(json.dumps(line))
    assert old == record
    assert old.inconclusive == inconclusive_reason(old) == "wall_clock"

    recorded = read_attempt(json.dumps({**line, "inconclusive": None}))
    assert recorded.inconclusive is None  # a recorded verdict stands


async def test_a_sandbox_that_fails_the_bench_makes_the_attempt_inconclusive(
    tmp_path: Path, tasks: list[Task], monkeypatch: pytest.MonkeyPatch
) -> None:
    run, write = DirSandbox.exec, DirSandbox.write_file

    async def busy_for_the_grader(self: DirSandbox, command: str, **options: float) -> object:
        if command == GRADE_COMMAND and (self.root / "answer.txt").read_text() == "0\n":
            raise SandboxBusy
        return await run(self, command, **options)

    async def gone_when_seeding(self: DirSandbox, path: str, data: bytes) -> None:
        if data == b"What is 1 + 0?\n":
            raise SandboxUnavailable("no daemon")
        await write(self, path, data)

    monkeypatch.setattr(DirSandbox, "exec", busy_for_the_grader)
    monkeypatch.setattr(DirSandbox, "write_file", gone_when_seeding)
    runtime, driver = fake_runtime(tmp_path, tasks)

    records = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1)

    assert [(r.task, r.passed, r.inconclusive, r.steps) for r in records] == [
        ("t0", False, "sandbox", 2),
        ("t1", False, "sandbox", 0),
    ]
    assert records[1].grader_output == "no daemon"
    assert len(driver.seen) == 1
    assert len(runtime.sandboxes.destroyed) == 2


async def test_session_gets_the_task_budget_a_seed_per_repeat_and_the_prompt_with_checks(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    config = SessionConfig(seed=7, budgets=Budgets(max_steps=99, max_tokens=5000))

    await run_tasks(runtime, tasks, {"x": config}, repeats=2, concurrency=1)

    seen = [(c.budgets.max_steps, c.budgets.max_seconds, c.seed) for _, c, _ in driver.seen]
    assert seen == [(10, 100, 7), (11, 101, 7), (10, 100, 8), (11, 101, 8)]
    assert {c.budgets.max_tokens for _, c, _ in driver.seen} == {5000}
    _, _, message = driver.seen[1]
    assert message.text == tasks[1].spec.prompt
    assert message.checks == tasks[1].spec.checks
    assert [check.command for check in message.checks] == ["test -s answer.txt"]


async def test_a_budget_given_for_the_run_replaces_the_tasks_own(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    cap = {"max_seconds": 5000, "max_tokens": 7}

    await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1, budget=cap)

    budgets = [config.budgets for _, config, _ in driver.seen]
    found = [(b.max_steps, b.max_seconds, b.max_tokens) for b in budgets]
    assert found == [(10, 5000, 7), (11, 5000, 7)]


async def test_a_run_that_grades_nothing_leaves_each_workspace_as_the_run_left_it(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)

    records = await run_tasks(
        runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1, grade=False
    )

    assert [(record.passed, record.grader_output) for record in records] == [(False, "")] * 2
    assert runtime.sandboxes.destroyed == []
    for number, (session_id, _, _) in enumerate(driver.seen):
        workspace = tmp_path / "sandboxes" / session_id
        assert (workspace / "answer.txt").read_text() == f"{number}\n"
        assert not (workspace / GRADING_DIR).exists()


async def test_an_unseeded_config_stays_unseeded(tmp_path: Path, tasks: list[Task]) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=2, concurrency=2)
    assert {config.seed for _, config, _ in driver.seen} == {None}


async def test_sandboxes_and_sessions_are_cleaned_up_and_the_sink_gets_the_log(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    received: list[tuple[AttemptRecord, Sequence[Event]]] = []

    async def sink(record: AttemptRecord, events: Sequence[Event]) -> None:
        received.append((record, events))

    records = await run_tasks(
        runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=2, on_attempt=sink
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
    records = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1)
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
            runtime, tasks[:1], {"x": SessionConfig()}, repeats=1, concurrency=1
        )
    finally:
        for path in (tmp_path / "sandboxes").glob("*/.singletree/bench"):
            path.chmod(0o755)
    assert [record.passed for record in records] == [False]


async def test_attempts_an_interrupted_run_measured_are_kept_and_not_run_again(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks)
    first = await run_tasks(runtime, tasks[:1], {"x": SessionConfig()}, repeats=1, concurrency=1)
    other_label = [first[0].model_copy(update={"config": "y", "task": "t1"})]

    records = await run_tasks(
        runtime,
        tasks,
        {"x": SessionConfig()},
        repeats=2,
        concurrency=1,
        measured=[*first, *other_label],
    )

    assert [(r.task, r.repeat) for r in records] == [("t0", 0), ("t1", 0), ("t0", 1), ("t1", 1)]
    assert records[0] is first[0]
    prompts = {task.spec.prompt: task.id for task in tasks}
    assert [prompts[message.text] for _, _, message in driver.seen] == ["t0", "t1", "t0", "t1"]


CONFIGS = {
    "baseline": SessionConfig(),
    "repair=false": SessionConfig(features=Features(repair=False)),
    "env_brief=false": SessionConfig(features=Features(env_brief=False)),
    "stall_guard=false": SessionConfig(features=Features(stall_guard=False)),
}


def test_every_block_holds_every_configuration_once_in_an_order_of_its_own(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 6)
    labels = list(CONFIGS)

    plan = schedule(tasks, labels, repeats=2, seed=3)

    blocks = [plan[start : start + len(labels)] for start in range(0, len(plan), len(labels))]
    assert [{planned.block for planned in block} for block in blocks] == [
        {(repeat, task.id)} for repeat in range(2) for task in tasks
    ]
    orders = [tuple(planned.label for planned in block) for block in blocks]
    assert all(sorted(order) == sorted(labels) for order in orders)
    assert len(set(orders)) > 6
    assert len({order[0] for order in orders}) > 1


def test_the_order_depends_on_the_seed_and_the_block_alone(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 6)
    labels = list(CONFIGS)
    plan = schedule(tasks, labels, repeats=2, seed=3)
    assert schedule(tasks, labels, repeats=2, seed=3) == plan
    assert schedule(tasks, labels, repeats=2, seed=4) != plan
    fewer = schedule(tasks[2:], labels, repeats=1, seed=3)
    assert fewer == [p for p in plan if p.repeat == 0 and p.task in tasks[2:]]


def attempted(driver: ScriptedDriver, tasks: Sequence[Task]) -> list[tuple[str, str]]:
    """The task and the configuration of every run the driver was given, in order."""
    by_prompt = {task.spec.prompt: task.id for task in tasks}
    by_features = {config.features: label for label, config in CONFIGS.items()}
    return [
        (by_prompt[message.text], by_features[config.features])
        for _, config, message in driver.seen
    ]


async def test_attempts_run_block_by_block_in_the_scheduled_order(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 3)
    runtime, driver = fake_runtime(tmp_path, tasks)
    finished: list[int] = []

    async def on_block(records: Sequence[AttemptRecord]) -> None:
        finished.append(len(records))

    records = await run_tasks(
        runtime, tasks, CONFIGS, repeats=2, concurrency=1, seed=5, on_block=on_block
    )

    plan = schedule(tasks, list(CONFIGS), repeats=2, seed=5)
    assert attempted(driver, tasks) == [(p.task.id, p.label) for p in plan]
    assert [(r.config, r.task, r.repeat) for r in records] == [p.key for p in plan]
    assert finished == [4, 8, 12, 16, 20, 24]


async def test_a_run_that_is_stopped_still_reports_every_block_it_finished(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 3)
    third, written = asyncio.Event(), asyncio.Event()
    runs = 0

    async def hold_the_third(sandbox: DirSandbox) -> None:
        nonlocal runs
        runs += 1
        if runs == 3:
            third.set()
            await asyncio.Event().wait()  # until the run is stopped

    runtime, _ = fake_runtime(tmp_path / "runtime", tasks, before_end=hold_the_third)
    reported: list[int] = []

    async def on_block(records: Sequence[AttemptRecord]) -> None:
        await written.wait()  # a report that takes its time
        reported.append(len(records))

    run = asyncio.create_task(
        run_tasks(
            runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1, on_block=on_block
        )
    )
    # By now the report of the first block is being written and that of the second waits for it.
    await third.wait()
    run.cancel()
    stopped, _ = await asyncio.wait({run}, timeout=0.2)
    assert not stopped, "the run did not wait for the reports"
    written.set()

    with pytest.raises(asyncio.CancelledError):
        await run
    assert reported == [1, 2]
    assert list((tmp_path / "runtime" / "sandboxes").iterdir()) == []


async def test_attempts_of_a_block_stay_together_when_several_run_at_once(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 4)
    runtime, driver = fake_runtime(tmp_path, tasks, work_s=0.005)

    await run_tasks(runtime, tasks, CONFIGS, repeats=1, concurrency=3, seed=5)

    ran = [task for task, _ in attempted(driver, tasks)]
    for number, task in enumerate(tasks):
        places = [place for place, name in enumerate(ran) if name == task.id]
        assert 4 * number - 3 < places[0]
        assert places[-1] < 4 * (number + 1) + 3


class Busy:
    """A machine that is too busy for the first `spells` tries of each of these attempts."""

    def __init__(self, spells: dict[tuple[str, bool], int]) -> None:
        self._left = Counter(spells)  # (task, features.repair) -> tries still to spoil

    def __call__(self, task: Task, config: SessionConfig) -> bool:
        key = (task.id, config.features.repair)
        self._left[key] -= 1
        return self._left[key] >= 0


async def test_an_inconclusive_attempt_is_tried_again_after_the_others_until_it_counts(
    tmp_path: Path,
) -> None:
    tasks = micro_suite(tmp_path / "suite", 3)
    stuck = Busy({("t0", True): 1, ("t1", False): 2})
    runtime, driver = fake_runtime(tmp_path, tasks, stuck=stuck)
    configs = {label: CONFIGS[label] for label in ("baseline", "repair=false")}
    tries: list[AttemptRecord] = []
    pauses: list[tuple[float, int]] = []

    async def on_attempt(record: AttemptRecord, events: Sequence[Event]) -> None:
        tries.append(record)

    async def sleep(seconds: float) -> None:
        pauses.append((seconds, len(tries)))

    records = await run_tasks(
        runtime,
        tasks,
        configs,
        repeats=1,
        concurrency=1,
        retries=4,
        on_attempt=on_attempt,
        sleep=sleep,
    )

    again = [("t0", "baseline"), ("t1", "repair=false"), ("t1", "repair=false")]
    assert attempted(driver, tasks)[6:] == again
    assert pauses == [(runner.RETRY_PAUSE_S, 6), (runner.RETRY_PAUSE_S, 8)]
    assert Counter(record.inconclusive for record in tries) == {None: 6, "no_model_step": 3}
    assert len(records) == 6
    assert all(record.passed and record.inconclusive is None for record in records)


async def test_an_attempt_that_stays_inconclusive_is_given_up_after_the_retries(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, driver = fake_runtime(tmp_path, tasks, stuck=Busy({("t1", True): 99}))
    pauses: list[float] = []

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)

    configs = {"baseline": SessionConfig()}
    records = await run_tasks(
        runtime, tasks, configs, repeats=1, concurrency=1, retries=2, sleep=sleep
    )

    assert [task for task, _ in attempted(driver, tasks)] == ["t0", "t1", "t1", "t1"]
    assert len(pauses) == 2
    assert [record.inconclusive for record in records] == [None, "no_model_step"]


async def test_a_resumed_run_makes_the_missing_and_the_inconclusive_attempts_in_order(
    tmp_path: Path,
) -> None:
    tasks = micro_suite(tmp_path / "suite", 3)
    plan = schedule(tasks, list(CONFIGS), repeats=1, seed=5)
    runtime, _ = fake_runtime(tmp_path / "first", tasks, stuck=Busy({("t0", False): 1}))
    first = await run_tasks(runtime, tasks[:2], CONFIGS, repeats=1, concurrency=1, seed=5)
    spoiled = [record for record in first if record.inconclusive]
    assert [(record.task, record.config) for record in spoiled] == [("t0", "repair=false")]
    # t1's baseline was inconclusive once too, and conclusive when it was tried again.
    earlier = next(r for r in first if (r.task, r.config) == ("t1", "baseline"))
    earlier = earlier.model_copy(update={"inconclusive": "wall_clock"})

    runtime, driver = fake_runtime(tmp_path / "second", tasks)
    records = await run_tasks(
        runtime, tasks, CONFIGS, repeats=1, concurrency=1, seed=5, measured=[earlier, *first]
    )

    last_block = [(p.task.id, p.label) for p in plan if p.task.id == "t2"]
    assert attempted(driver, tasks) == [("t0", "repair=false"), *last_block]
    assert [(r.config, r.task, r.repeat) for r in records] == [p.key for p in plan]
    assert {record.inconclusive for record in records} == {None}


async def test_no_more_attempts_run_at_once_than_the_limit(tmp_path: Path) -> None:
    tasks = micro_suite(tmp_path / "suite", 3)
    runtime, driver = fake_runtime(tmp_path, tasks, work_s=0.02)
    records = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=2, concurrency=2)
    assert len(records) == 6
    assert driver.peak == 2


async def test_a_run_that_never_ends_is_incomplete_but_still_graded(
    tmp_path: Path, tasks: list[Task]
) -> None:
    runtime, _ = fake_runtime(tmp_path, tasks, solves=only_t0, finish=False)
    records = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1)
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

    records = await run_tasks(runtime, tasks[:1], {"x": config}, repeats=1, concurrency=1)

    assert driver.cancelled == 1
    assert [(r.run_status, r.steps, r.passed) for r in records] == [("incomplete", 0, False)]
    assert await runtime.store.claim("other", lease_s=1) == []


class CountingStore(MemoryStore):
    def __init__(self, *, keep_lease: bool) -> None:
        super().__init__()
        self.heartbeats = 0
        self.beaten_twice = asyncio.Event()
        self._keep_lease = keep_lease

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        self.heartbeats += 1
        if self.heartbeats == 2:
            self.beaten_twice.set()
        return self._keep_lease and await super().heartbeat(session_id, worker_id, lease_s=lease_s)


async def test_the_lease_is_kept_alive_while_the_run_works(
    tmp_path: Path, tasks: list[Task]
) -> None:
    store = CountingStore(keep_lease=True)

    async def outlast_two_heartbeats(sandbox: DirSandbox) -> None:
        await asyncio.wait_for(store.beaten_twice.wait(), timeout=10)

    runtime, _ = fake_runtime(
        tmp_path, tasks[:1], store=store, lease_s=0.03, before_end=outlast_two_heartbeats
    )
    records = await run_tasks(runtime, tasks[:1], {"x": SessionConfig()}, repeats=1, concurrency=1)
    assert store.heartbeats >= 2
    assert records[0].passed


async def test_a_lost_lease_stops_the_bench(tmp_path: Path, tasks: list[Task]) -> None:
    store = CountingStore(keep_lease=False)
    runtime, driver = fake_runtime(tmp_path, tasks, store=store, lease_s=0.03, work_s=30)
    with pytest.raises(ExceptionGroup) as caught:
        await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=2)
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
        await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=1)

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
        await run_tasks(runtime, tasks, {"x": config}, repeats=repeats, concurrency=concurrency)
    assert driver.seen == []


async def test_a_negative_number_of_retries_is_refused(tmp_path: Path, tasks: list[Task]) -> None:
    runtime, _ = fake_runtime(tmp_path, tasks)
    with pytest.raises(ValueError, match="retries cannot be negative"):
        await run_tasks(runtime, tasks, CONFIGS, repeats=1, concurrency=1, retries=-1)


async def test_tasks_of_the_real_suite_are_graded_the_same_way(tmp_path: Path) -> None:
    tasks = load_suite(REAL_SUITE, only=["edit-slugify", "ground-config-env", "shell-conf-archive"])

    def all_but_the_archive(task: Task, config: SessionConfig) -> bool:
        return task.id != "shell-conf-archive"

    runtime, _ = fake_runtime(tmp_path, tasks, solves=all_but_the_archive)
    records = await run_tasks(runtime, tasks, {"x": SessionConfig()}, repeats=1, concurrency=3)
    assert {record.task: record.passed for record in records} == {
        "edit-slugify": True,
        "ground-config-env": True,
        "shell-conf-archive": False,
    }

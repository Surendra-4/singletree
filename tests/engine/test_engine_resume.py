"""Crash and resume: a session cut at any point of its log and picked up by a fresh engine ends
where the uninterrupted session ended, and no finished tool call runs twice."""

from __future__ import annotations

from collections.abc import Sequence
from functools import reduce

import pytest
from engine_kit import FakeSandbox, Ids, Kit, ScriptedStep, call, step

from singletree.engine import driver
from singletree.events import (
    Check,
    CheckCompleted,
    Event,
    GuardIntervened,
    ModelCompleted,
    RunCompleted,
    SessionConfig,
    ToolCompleted,
)
from singletree.protocols import AssistantStep, ExecResult, ToolOutcome, TranscriptItem
from singletree.state import apply, fold

TESTS = Check(name="tests", command="pytest -q")
CHECK_RUNS = [
    ExecResult(exit_code=1, stdout="FAILED test_add", stderr=""),
    ExecResult(exit_code=0, stdout="2 passed", stderr=""),
]


def script() -> list[ScriptedStep]:
    """A session that uses every kind of step: the environment brief, parallel calls, a
    mutating tool with a snapshot, an empty reply, a failed check round, two stalls, the
    answer the second stall asks for with no tools on offer, and a passing check round.
    Every tool in it is idempotent, so a call cut short by a crash gives the same result."""
    return [
        step(call("c1", "read_file", path="a.py"), text="Let me look."),
        step(
            call("c2", "write_file", path="a.py", content="v1"),
            call("c3", "read_file", path="b.py"),
        ),
        step(text=""),
        step(text="Done."),
        step(call("c4", "write_file", path="a.py", content="v2")),
        *[step(call(f"r{n}", "read_file", path="a.py")) for n in range(6)],
        step(text="Fixed and verified."),
    ]


async def session(steps: Sequence[ScriptedStep], check_runs: Sequence[ExecResult], ids: Ids) -> Kit:
    kit = Kit(steps, sandbox=FakeSandbox({TESTS.command: check_runs}), ids=ids)
    return await kit.open(SessionConfig())


async def uninterrupted() -> list[Event]:
    kit = await session(script(), CHECK_RUNS, Ids())
    await kit.say("make the tests pass", checks=[TESTS])
    await kit.drive()
    return await kit.events()


async def resumed(prefix: Sequence[Event]) -> Kit:
    """A fresh store, engine and worker holding only `prefix`, with the rest of the script."""
    steps_done = sum(isinstance(event.data, ModelCompleted) for event in prefix)
    checks_done = sum(isinstance(event.data, CheckCompleted) for event in prefix)
    kit = await session(script()[steps_done:], CHECK_RUNS[checks_done:], Ids(start=1000))
    await kit.send(prefix[1].data)
    await kit.store.claim("w2", lease_s=30)
    if len(prefix) > 2:
        await kit.store.append(kit.session_id, [event.data for event in prefix[2:]], writer="w2")
    await kit.drive("w2")
    return kit


def shape(transcript: Sequence[TranscriptItem]) -> list[dict[str, object]]:
    """The transcript with generated ids replaced by the order they first appear in, so two
    sessions that made different ids for the same things compare equal."""
    names: dict[str, str] = {}

    def name(generated: str) -> str:
        return names.setdefault(generated, f"id{len(names)}")

    items = []
    for item in transcript:
        dumped = item.model_dump()
        if isinstance(item, AssistantStep | ToolOutcome):
            dumped["call_id"] = name(item.call_id)
        if isinstance(item, AssistantStep):
            dumped["calls"] = [
                {**asked, "call_id": name(asked["call_id"])} for asked in dumped["calls"]
            ]
        items.append(dumped)
    return items


def ending(events: Sequence[Event]) -> RunCompleted:
    done = events[-1].data
    assert isinstance(done, RunCompleted)
    return done


async def test_the_recorded_session_exercises_what_it_claims_to() -> None:
    recorded = await uninterrupted()
    types = [event.data.type for event in recorded]
    for expected in (
        "tool.requested",
        "workspace.snapshotted",
        "check.completed",
        "run.completed",
    ):
        assert expected in types
    assert types.count("model.completed") == len(script())
    guards = [event.data for event in recorded if isinstance(event.data, GuardIntervened)]
    assert [(guard.kind, guard.detail.get("final_only", False)) for guard in guards] == [
        ("empty_output", False),
        ("check_failed", False),
        ("stall", False),
        ("stall", True),
    ]


@pytest.mark.parametrize("page", [500, 3], ids=["one page", "pages of three"])
async def test_resuming_from_any_prefix_of_the_log_ends_like_the_uninterrupted_session(
    page: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drive reads the log it resumes from a page at a time, however long it is."""
    monkeypatch.setattr(driver, "_PAGE", page)
    recorded = await uninterrupted()
    expected_transcript = shape(fold(recorded).transcript)
    expected = ending(recorded)
    assert (expected.status, expected.verified) == ("completed", True)

    for cut in range(2, len(recorded) + 1):
        prefix = recorded[:cut]
        kit = await resumed(prefix)
        events = await kit.events()

        where = f"resumed after {cut} events ({prefix[-1].data.type})"
        assert shape(fold(events).transcript) == expected_transcript, where
        done = ending(events)
        assert (done.status, done.verified, done.final_text, done.steps, done.usage) == (
            expected.status,
            expected.verified,
            expected.final_text,
            expected.steps,
            expected.usage,
        ), where
        finished = {e.data.call_id for e in prefix if isinstance(e.data, ToolCompleted)}
        assert not finished & set(kit.tools.ran), where
        assert len(await kit.of(RunCompleted)) == 1, where
        # The script's last step is the answer the second stall asked for: an engine that
        # resumes before it offers that step no tools, and every step before it all of them.
        offered = kit.steps.offered
        assert all(offered[:-1]), where
        assert offered[-1:] in ([], [()]), where


async def test_a_recorded_session_folds_the_same_whole_or_resumed_from_any_point() -> None:
    recorded = await uninterrupted()
    whole = fold(recorded)
    for cut in range(len(recorded) + 1):
        assert reduce(apply, recorded[cut:], fold(recorded[:cut])) == whole


@pytest.mark.parametrize("worker_id", ["w1", "w2"])
async def test_driving_a_finished_session_again_appends_nothing(worker_id: str) -> None:
    kit = await session(script(), CHECK_RUNS, Ids())
    await kit.say("make the tests pass", checks=[TESTS])
    first = await kit.drive()
    head = len(await kit.events())

    again = await kit.drive(worker_id)

    assert (again.outcome, again.seen_seq) == ("idle", first.seen_seq)
    assert len(await kit.events()) == head

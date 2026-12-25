"""The stall guard, the invalid-call guard and the empty-output guard."""

from __future__ import annotations

from engine_kit import SPECS, T0, bad_call, call, model_step, quiet, running, then
from pydantic import JsonValue

from singletree.engine import guards
from singletree.engine.decide import Append, CallModel, decide
from singletree.events import (
    ErrorInfo,
    EventData,
    Features,
    GuardIntervened,
    ModelCompleted,
    RunCompleted,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
)
from singletree.state import OpenRun, SessionState


def tool_step(
    n: int, tool: str = "read_file", *, ok: bool = True, output: str = "same", **args: JsonValue
) -> list[EventData]:
    """Model step `n` calling one tool, and that call's result."""
    return [
        *model_step(f"g{n}", call(f"c{n}", tool, **args)),
        ToolStarted(call_id=f"c{n}"),
        ToolCompleted(call_id=f"c{n}", ok=ok, output=output),
    ]


def open_run(state: SessionState) -> OpenRun:
    assert state.run is not None
    return state.run


def repeats(count: int, start: int = 1) -> list[EventData]:
    return [e for n in range(start, start + count) for e in tool_step(n, path="a.py")]


def settle(state: SessionState) -> tuple[SessionState, EventData]:
    """Apply what `decide` appends and return the new state and the last appended event."""
    effect = decide(state, now=T0, specs=SPECS)
    assert isinstance(effect, Append)
    return then(state, *effect.events), effect.events[-1]


# ---- stall guard


def test_the_same_call_with_the_same_result_three_times_is_a_stall() -> None:
    verdict = guards.stall(open_run(running(*repeats(3))))
    assert isinstance(verdict, GuardIntervened)
    assert verdict.kind == "stall"
    assert verdict.note == (
        'You ran read_file({"path":"a.py"}) 3 times in a row with the same result. '
        "That is not making progress. Do not repeat it: take a different step, or give your "
        "final answer if the task is done."
    )


def test_two_repeats_or_changing_results_are_not_a_stall() -> None:
    assert guards.stall(open_run(running(*repeats(2)))) is None
    changing = [e for n in range(1, 4) for e in tool_step(n, output=f"line {n}", path="a.py")]
    assert guards.stall(open_run(running(*changing))) is None


def test_two_calls_taking_turns_over_six_steps_is_a_stall() -> None:
    turns = [e for n in range(1, 7) for e in tool_step(n, path="a.py" if n % 2 else "b.py")]
    verdict = guards.stall(open_run(running(*turns)))
    assert isinstance(verdict, GuardIntervened)
    assert 'read_file({"path":"a.py"}) and read_file({"path":"b.py"})' in verdict.note
    assert guards.stall(open_run(running(*turns[:-5]))) is None


def test_four_failed_calls_in_a_row_is_a_stall() -> None:
    failures = [
        e for n in range(1, 5) for e in tool_step(n, ok=False, output=f"no {n}", path=f"{n}.py")
    ]
    verdict = guards.stall(open_run(running(*failures)))
    assert isinstance(verdict, GuardIntervened)
    assert verdict.note.startswith("Your last 4 tool calls failed.")
    assert guards.stall(open_run(running(*failures[:-5]))) is None


def test_the_first_two_stalls_get_a_note_and_the_third_ends_the_run() -> None:
    state = running(*repeats(3))
    state, first = settle(state)
    assert isinstance(first, GuardIntervened)
    assert first.detail == {"trigger": 1}
    assert decide(state, now=T0, specs=SPECS) == CallModel()  # the count starts afresh

    state, second = settle(then(state, *repeats(3, start=4)))
    assert isinstance(second, GuardIntervened)
    assert second.detail == {"trigger": 2}

    state, done = settle(then(state, *repeats(3, start=7)))
    assert isinstance(done, RunCompleted)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("stalled", "stalled")
    assert state.run is None


def test_the_stall_guard_can_be_switched_off() -> None:
    config = quiet(Features(env_brief=False, stall_guard=False))
    assert decide(running(*repeats(3), config=config), now=T0, specs=SPECS) == CallModel()


def test_harness_calls_and_invalid_calls_do_not_count_as_actions() -> None:
    listing = ToolCall(call_id="h1", name="list_files", args={"path": "."})
    state = running(
        ToolRequested(call=listing, origin="harness", rule="harness"),
        ToolStarted(call_id="h1"),
        ToolCompleted(call_id="h1", ok=False, output="no"),
        *model_step("g1", bad_call("c1")),
        ToolCompleted(call_id="c1", ok=False, error=bad_call("c1").invalid),
    )
    assert open_run(state).actions == ()


# ---- invalid-call guard


def invalid_steps(count: int, start: int = 1) -> list[EventData]:
    events: list[EventData] = []
    for n in range(start, start + count):
        events += model_step(f"g{n}", bad_call(f"c{n}"))
        events.append(ToolCompleted(call_id=f"c{n}", ok=False, error=bad_call(f"c{n}").invalid))
    return events


def test_three_steps_of_only_invalid_calls_get_one_note() -> None:
    assert guards.invalid_calls(open_run(running(*invalid_steps(2)))) is None
    state, note = settle(running(*invalid_steps(3)))
    assert isinstance(note, GuardIntervened)
    assert (note.kind, note.detail) == ("repair_limit", {"streak": 3})
    assert decide(state, now=T0, specs=SPECS) == CallModel()
    assert guards.invalid_calls(open_run(then(state, *invalid_steps(1, start=4)))) is None


def test_six_steps_of_only_invalid_calls_fail_the_run() -> None:
    state, _ = settle(running(*invalid_steps(3)))
    _, done = settle(then(state, *invalid_steps(3, start=4)))
    assert isinstance(done, RunCompleted)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("failed", "repair_limit")


def test_a_step_with_a_valid_call_ends_the_invalid_streak() -> None:
    state = running(*invalid_steps(2), *tool_step(3, path="a.py"), *invalid_steps(2, start=4))
    assert open_run(state).invalid_streak == 2
    assert guards.invalid_calls(open_run(state)) is None


# ---- empty-output guard


def test_the_third_empty_step_in_a_row_fails_the_run() -> None:
    state = running()
    for n in (1, 2):
        state, note = settle(then(state, ModelCompleted(call_id=f"g{n}")))
        assert isinstance(note, GuardIntervened)
        assert (note.kind, note.detail) == ("empty_output", {"streak": n})
    _, done = settle(then(state, ModelCompleted(call_id="g3")))
    assert isinstance(done, RunCompleted)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("failed", "unusable_output")


def test_the_empty_output_note_says_why_the_reply_could_not_be_read() -> None:
    problem = ErrorInfo(kind="bad_json", message="unexpected end of input")
    state = running(ModelCompleted(call_id="g1", text="{", parse_error=problem))
    verdict = guards.empty_output(open_run(state), problem)
    assert isinstance(verdict, GuardIntervened)
    assert verdict.note == "Your last reply could not be used. unexpected end of input"
    empty = guards.empty_output(open_run(state), None)
    assert isinstance(empty, GuardIntervened)
    assert empty.note == "Your last reply was empty. Call a tool, or give your final answer."


def test_a_usable_step_ends_the_empty_streak() -> None:
    state = running(
        ModelCompleted(call_id="g1"),
        ModelCompleted(call_id="g2"),
        *tool_step(3, path="a.py"),
        ModelCompleted(call_id="g4"),
    )
    assert open_run(state).empty_streak == 1

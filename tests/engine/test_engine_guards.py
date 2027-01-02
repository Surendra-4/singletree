"""The stall guard, the invalid-call guard and the empty-output guard."""

from __future__ import annotations

import pytest
from engine_kit import (
    SPECS,
    T0,
    bad_call,
    call,
    log,
    model_requested,
    model_step,
    quiet,
    running,
    then,
)
from pydantic import JsonValue

from singletree.engine import guards
from singletree.engine.decide import Append, CallModel, RunCheck, decide
from singletree.events import (
    Check,
    CheckCompleted,
    ErrorInfo,
    EventData,
    Features,
    GuardIntervened,
    MessageDelivered,
    ModelCompleted,
    ModelFailed,
    ProposedCall,
    RunCompleted,
    RunStarted,
    SessionConfig,
    SessionCreated,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    UserMessage,
)
from singletree.state import OpenRun, SessionState, fold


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


def stall(state: SessionState) -> GuardIntervened | ErrorInfo | None:
    return guards.stall(open_run(state), Features(), list(SPECS))


def cycle(count: int, start: int = 1) -> list[EventData]:
    """Reads of four files in turn, each file with the same result every time."""
    return [
        e
        for n in range(start, start + count)
        for e in tool_step(n, path=f"{n % 4}.py", output=f"{n % 4}")
    ]


def asked_for_the_answer(config: SessionConfig | None = None) -> SessionState:
    """A run that stalled twice: the second note took the tools away for the next step."""
    state, _ = settle(running(*repeats(3), config=config))
    state, second = settle(then(state, *repeats(3, start=4)))
    assert isinstance(second, GuardIntervened)
    assert second.detail == {"trigger": 2, "final_only": True}
    return state


# ---- stall guard


def test_the_same_call_with_the_same_result_three_times_is_a_stall() -> None:
    verdict = stall(running(*repeats(3)))
    assert isinstance(verdict, GuardIntervened)
    assert verdict.kind == "stall"
    assert verdict.note == (
        'You ran read_file({"path":"a.py"}) 3 times in a row with the same result. '
        "That is not making progress. You have not used `list_files`, `write_file` or `run` in "
        "this run yet."
    )


def test_two_repeats_or_changing_results_are_not_a_stall() -> None:
    assert stall(running(*repeats(2))) is None
    changing = [e for n in range(1, 4) for e in tool_step(n, output=f"line {n}", path="a.py")]
    assert stall(running(*changing)) is None


def test_two_calls_taking_turns_over_six_steps_is_a_stall() -> None:
    turns = [e for n in range(1, 7) for e in tool_step(n, path="a.py" if n % 2 else "b.py")]
    verdict = stall(running(*turns))
    assert isinstance(verdict, GuardIntervened)
    assert 'read_file({"path":"a.py"}) and read_file({"path":"b.py"})' in verdict.note
    assert stall(running(*turns[:-5])) is None


def test_four_failed_calls_in_a_row_is_a_stall() -> None:
    failures = [
        e for n in range(1, 5) for e in tool_step(n, ok=False, output=f"no {n}", path=f"{n}.py")
    ]
    verdict = stall(running(*failures))
    assert isinstance(verdict, GuardIntervened)
    assert verdict.note.startswith("Your last 4 tool calls failed.")
    assert stall(running(*failures[:-5])) is None


def test_the_first_stall_gets_a_note_and_the_second_asks_for_the_final_answer() -> None:
    state, first = settle(running(*repeats(3)))
    assert isinstance(first, GuardIntervened)
    assert first.detail == {"trigger": 1}
    assert open_run(state).forced_answer is None
    assert decide(state, now=T0, specs=SPECS) == CallModel()  # the count starts afresh

    state, second = settle(then(state, *repeats(3, start=4)))
    assert isinstance(second, GuardIntervened)
    assert second.kind == "stall"
    assert second.detail == {"trigger": 2, "final_only": True}
    assert second.note == (
        'You ran read_file({"path":"a.py"}) 3 times in a row with the same result. '
        "You are repeating yourself. No tools are available in your next step. "
        "Give your final answer now: say what is done and what is not done."
    )
    assert open_run(state).forced_answer == "due"
    assert decide(state, now=T0, specs=SPECS) == CallModel()


def test_a_usable_answer_to_that_step_concludes_the_run_the_normal_way() -> None:
    state = then(asked_for_the_answer(), *model_step("g7", text="I read a.py. Nothing else."))
    assert open_run(state).forced_answer is None
    _, done = settle(state)
    assert isinstance(done, RunCompleted)
    assert (done.status, done.final_text, done.error) == (
        "completed",
        "I read a.py. Nothing else.",
        None,
    )


@pytest.mark.parametrize(
    "reply",
    [
        ModelCompleted(call_id="g7", text="  "),
        ModelCompleted(
            call_id="g7",
            text="{'final': ",
            parse_error=ErrorInfo(kind="parse_error", message="unexpected end of input"),
        ),
    ],
)
def test_an_unusable_reply_to_that_step_ends_the_run_as_stalled(reply: ModelCompleted) -> None:
    state = then(asked_for_the_answer(), model_requested("g7"), reply)
    assert open_run(state).forced_answer == "missed"
    effect = decide(state, now=T0, specs=SPECS)
    assert isinstance(effect, Append)
    (done,) = effect.events
    assert isinstance(done, RunCompleted)
    assert (done.status, done.final_text, done.error) == ("stalled", "", guards.NO_FINAL_ANSWER)


@pytest.mark.parametrize("proposed", [call("c7", "read_file", path="a.py"), bad_call("c7")])
def test_tool_calls_in_that_step_are_closed_unrun_and_the_run_ends_as_stalled(
    proposed: ProposedCall,
) -> None:
    state = then(asked_for_the_answer(), *model_step("g7", proposed, text="One more look."))
    effect = decide(state, now=T0, specs=SPECS)
    assert isinstance(effect, Append)
    closed, done = effect.events
    assert closed == ToolCompleted(call_id="c7", ok=False, error=guards.NO_FINAL_ANSWER)
    assert isinstance(done, RunCompleted)
    assert (done.status, done.final_text, done.steps) == ("stalled", "", 7)


def test_a_model_call_that_failed_is_tried_again_still_without_tools() -> None:
    flaky = ErrorInfo(kind="http_503", message="the server is loading", retryable=True)
    state = then(
        asked_for_the_answer(), model_requested("g7"), ModelFailed(call_id="g7", error=flaky)
    )
    assert open_run(state).forced_answer == "due"
    assert decide(state, now=T0, specs=SPECS) == CallModel(backoff_s=0.5)
    crashed = then(asked_for_the_answer(), model_requested("g7"))
    crashed, _ = settle(crashed)  # closed as interrupted
    assert open_run(crashed).forced_answer == "due"
    assert decide(crashed, now=T0, specs=SPECS) == CallModel()


def test_a_failed_check_gives_the_tools_back_and_the_next_stall_ends_the_run() -> None:
    tests = Check(name="tests", command="pytest -q")
    state = fold(
        log(
            SessionCreated(config=quiet()),
            UserMessage(message_id="m1", text="go", checks=(tests,)),
            RunStarted(run_id="run_1"),
            MessageDelivered(message_id="m1"),
            *repeats(3),
        )
    )
    state, _ = settle(state)
    state, _ = settle(then(state, *repeats(3, start=4)))
    state = then(state, *model_step("g7", text="Done."))
    assert decide(state, now=T0, specs=SPECS) == RunCheck(tests)

    state, note = settle(then(state, CheckCompleted(name="tests", ok=False, exit_code=1)))
    assert isinstance(note, GuardIntervened)
    assert note.kind == "check_failed"
    assert open_run(state).forced_answer is None
    assert decide(state, now=T0, specs=SPECS) == CallModel()

    state, done = settle(then(state, *repeats(3, start=8)))
    assert isinstance(done, RunCompleted)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("stalled", "stalled")
    assert done.error.message.startswith('You ran read_file({"path":"a.py"}) 3 times')
    assert state.run is None


def test_a_message_from_the_user_gives_the_tools_back_and_restarts_the_stall_guard() -> None:
    redirect = UserMessage(message_id="m2", text="Read b.py instead.", delivery="next_step")
    state = then(asked_for_the_answer(), redirect)
    assert open_run(state).forced_answer == "due"  # said, and not yet shown to the model

    state, delivered = settle(state)
    assert delivered == MessageDelivered(message_id="m2")
    run = open_run(state)
    assert (run.forced_answer, run.stall_triggers, run.actions) == (None, 0, ())
    assert decide(state, now=T0, specs=SPECS) == CallModel()

    state, first = settle(then(state, *repeats(3, start=7)))
    assert isinstance(first, GuardIntervened)
    assert first.detail == {"trigger": 1}
    state, second = settle(then(state, *repeats(3, start=10)))
    assert isinstance(second, GuardIntervened)
    assert second.detail == {"trigger": 2, "final_only": True}
    assert open_run(state).forced_answer == "due"


def test_an_interrupt_that_stops_the_step_without_tools_gives_them_back() -> None:
    state = then(
        asked_for_the_answer(),
        model_requested("g7"),
        UserMessage(message_id="m2", text="Stop. Read b.py.", delivery="interrupt"),
    )
    state, closed = settle(state)
    assert isinstance(closed, ModelFailed)
    assert closed.error.kind == "interrupted"
    assert open_run(state).forced_answer == "due"

    state, delivered = settle(state)
    assert delivered == MessageDelivered(message_id="m2")
    assert open_run(state).forced_answer is None
    assert decide(state, now=T0, specs=SPECS) == CallModel()


def test_a_message_that_waits_for_the_end_of_the_run_leaves_the_answer_due() -> None:
    state = then(asked_for_the_answer(), UserMessage(message_id="m2", text="Then read b.py."))

    assert decide(state, now=T0, specs=SPECS) == CallModel()
    assert open_run(state).forced_answer == "due"
    assert open_run(state).stall_triggers == 2


def test_a_message_delivered_between_repeats_makes_the_guard_count_from_there() -> None:
    """A `next_step` message is delivered just before the guard is consulted. The repeats
    before it were work on the old instruction and are no evidence against the new one."""
    redirect = UserMessage(message_id="m2", text="Check it once more.", delivery="next_step")
    state, _ = settle(running(*repeats(3)))
    state, delivered = settle(then(state, *repeats(3, start=4), redirect))
    assert delivered == MessageDelivered(message_id="m2")
    assert open_run(state).stall_triggers == 0

    assert decide(state, now=T0, specs=SPECS) == CallModel()
    state = then(state, *repeats(2, start=7))
    assert decide(state, now=T0, specs=SPECS) == CallModel()
    state, note = settle(then(state, *repeats(1, start=9)))
    assert isinstance(note, GuardIntervened)
    assert note.detail == {"trigger": 1}


def test_with_final_on_stall_off_the_second_stall_is_a_note_like_the_first() -> None:
    config = quiet(Features(env_brief=False, final_on_stall=False))
    state, first = settle(running(*repeats(3), config=config))
    assert isinstance(first, GuardIntervened)
    assert first.detail == {"trigger": 1}

    state, second = settle(then(state, *repeats(3, start=4)))
    assert isinstance(second, GuardIntervened)
    assert second.detail == {"trigger": 2}
    assert second.note == first.note
    assert open_run(state).forced_answer is None
    assert decide(state, now=T0, specs=SPECS) == CallModel()

    state, done = settle(then(state, *repeats(3, start=7)))
    assert isinstance(done, RunCompleted)
    assert done.error is not None
    assert (done.status, done.error.kind, done.steps) == ("stalled", "stalled", 9)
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


def test_six_calls_in_a_row_that_each_repeat_an_earlier_one_are_a_stall() -> None:
    """Four files read in turn, which none of the other rules sees. Calls 5 to 10 repeat."""
    assert stall(running(*cycle(9))) is None  # call 4 was the first read of its file

    verdict = stall(running(*cycle(10)))

    assert isinstance(verdict, GuardIntervened)
    assert verdict.note.startswith(
        "None of your last 6 tool calls gave anything new: each one repeated an earlier call "
        "and got the same result as before. That is not making progress."
    )


def test_a_call_that_gets_a_new_result_is_not_a_repeat() -> None:
    changed = tool_step(8, path="0.py", output="0, changed")
    assert stall(running(*cycle(7), *changed, *cycle(2, start=9))) is None


def test_after_a_stall_note_it_takes_six_new_repeats_to_trigger_again() -> None:
    state, first = settle(running(*cycle(10)))
    assert isinstance(first, GuardIntervened)
    assert first.detail == {"trigger": 1}
    assert decide(state, now=T0, specs=SPECS) == CallModel()

    # They repeat calls from before the note: those still count.
    state = then(state, *cycle(5, start=11))
    assert decide(state, now=T0, specs=SPECS) == CallModel()
    state, second = settle(then(state, *cycle(1, start=16)))
    assert isinstance(second, GuardIntervened)
    assert second.detail == {"trigger": 2, "final_only": True}
    assert second.note.startswith("None of your last 6 tool calls gave anything new")


def test_a_message_delivered_into_the_run_makes_earlier_calls_no_repeats() -> None:
    redirect = UserMessage(message_id="m2", text="Now check them again.", delivery="next_step")
    state, delivered = settle(then(running(*cycle(4)), redirect))
    assert delivered == MessageDelivered(message_id="m2")
    assert open_run(state).seen == frozenset()

    assert stall(then(state, *cycle(6, start=5))) is None
    assert isinstance(stall(then(state, *cycle(10, start=5))), GuardIntervened)


def test_the_rule_for_repeats_not_in_a_row_can_be_switched_off() -> None:
    state = running(*cycle(12), config=quiet(Features(env_brief=False, repeat_guard=False)))

    assert decide(state, now=T0, specs=SPECS) == CallModel()
    assert open_run(state).seen == frozenset()
    assert not any(action.repeated for action in open_run(state).actions)


def test_a_stall_note_names_the_unused_tools_in_the_order_they_are_offered() -> None:
    ran = tool_step(1, "run", output="a.py", command="ls")
    _, note = settle(running(*ran, *repeats(3, start=2)))

    assert isinstance(note, GuardIntervened)
    assert note.note.endswith(
        "That is not making progress. You have not used `list_files` or `write_file` in this "
        "run yet."
    )


def test_a_tool_the_model_called_in_a_call_that_could_not_run_counts_as_used() -> None:
    invalid = bad_call("c1", "write_file")
    tried = [
        *model_step("g1", invalid),
        ToolCompleted(call_id="c1", ok=False, error=invalid.invalid),
    ]
    _, note = settle(running(*tried, *repeats(3, start=2)))

    assert isinstance(note, GuardIntervened)
    assert note.note.endswith("You have not used `list_files` or `run` in this run yet.")


def test_when_every_tool_was_used_the_note_asks_for_a_different_approach() -> None:
    used = [
        *tool_step(1, "list_files", output="a.py"),
        *tool_step(2, "write_file", output="Wrote a.py (1 line).", path="a.py", content="x"),
        *tool_step(3, "run", output="a.py", command="ls"),
    ]
    _, note = settle(running(*used, *repeats(3, start=4)))

    assert isinstance(note, GuardIntervened)
    assert note.note.endswith("That is not making progress. Take a different approach.")


def test_a_read_only_session_is_not_pointed_at_the_tools_that_change_files() -> None:
    _, note = settle(running(*repeats(3), config=quiet(permission_mode="readonly")))

    assert isinstance(note, GuardIntervened)
    assert note.note.endswith("You have not used `list_files` in this run yet.")


def test_with_stall_hint_off_the_note_asks_for_a_different_approach() -> None:
    config = quiet(Features(env_brief=False, stall_hint=False))
    _, note = settle(running(*repeats(3), config=config))

    assert isinstance(note, GuardIntervened)
    assert note.note == (
        'You ran read_file({"path":"a.py"}) 3 times in a row with the same result. '
        "That is not making progress. Take a different approach."
    )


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

"""The decision order, rule by rule, on states folded from hand-written logs."""

from __future__ import annotations

from datetime import timedelta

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

from singletree.engine.decide import (
    Append,
    Brief,
    CallModel,
    Effect,
    Idle,
    ProbeFiles,
    RunCheck,
    RunTool,
    StartRun,
    Wait,
    decide,
)
from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    Budgets,
    CancelRequested,
    Check,
    CheckCompleted,
    ErrorInfo,
    EventData,
    Features,
    FilesProbed,
    GuardIntervened,
    MessageDelivered,
    ModelCompleted,
    ModelFailed,
    Ref,
    RunCompleted,
    RunStarted,
    SessionConfig,
    SessionCreated,
    ToolCall,
    ToolCompleted,
    ToolRequested,
    ToolStarted,
    Usage,
    UserMessage,
)
from singletree.state import SessionState, fold

TESTS = Check(name="tests", command="pytest -q")
LINT = Check(name="lint", command="ruff check .")
FLAKY = ErrorInfo(kind="http_503", message="the server is loading", retryable=True)


def decided(state: SessionState, *, after_s: float = 0) -> Effect:
    return decide(state, now=T0 + timedelta(seconds=after_s), specs=SPECS)


def appended(state: SessionState, *, after_s: float = 0) -> tuple[EventData, ...]:
    effect = decided(state, after_s=after_s)
    assert isinstance(effect, Append)
    return effect.events


def checked(
    *datas: EventData, config: SessionConfig | None = None, text: str = "go"
) -> SessionState:
    """An open run whose user message, `text`, asked for two completion checks."""
    return fold(
        log(
            SessionCreated(config=config or quiet()),
            UserMessage(message_id="m1", text=text, checks=(TESTS, LINT)),
            RunStarted(run_id="run_1"),
            MessageDelivered(message_id="m1"),
            *datas,
        )
    )


# ---- rule 1: no open run


def test_no_run_and_nothing_queued_is_idle() -> None:
    assert decided(fold(log(SessionCreated(config=quiet())))) == Idle()


def test_queued_messages_start_a_run_that_takes_all_of_them() -> None:
    state = fold(
        log(
            SessionCreated(config=quiet()),
            UserMessage(message_id="m1", text="first"),
            UserMessage(message_id="m2", text="second", delivery="next_step"),
        )
    )
    assert decided(state) == StartRun(("m1", "m2"))


def test_a_finished_run_leaves_the_session_idle() -> None:
    state = running(*model_step("g1", text="Done."))
    assert decided(then(state, *appended(state))) == Idle()


# ---- rule 2: cancel requested


def test_cancel_closes_what_is_open_and_ends_the_run() -> None:
    state = running(
        *model_step("g1", call("c1", "run", command="make"), call("c2", "read_file", path="a.py")),
        ToolStarted(call_id="c1"),
        CancelRequested(),
    )
    started, waiting, done = appended(state)
    assert isinstance(started, ToolCompleted)
    assert isinstance(waiting, ToolCompleted)
    assert (started.call_id, started.ok, started.error and started.error.kind) == (
        "c1",
        False,
        "cancelled",
    )
    assert (waiting.call_id, waiting.ok) == ("c2", False)
    assert isinstance(done, RunCompleted)
    assert (done.run_id, done.status, done.error) == ("run_1", "cancelled", None)


def test_cancel_closes_a_model_call_that_has_no_result() -> None:
    closed, done = appended(running(model_requested("g1"), CancelRequested()))
    assert isinstance(closed, ModelFailed)
    assert (closed.call_id, closed.error.kind) == ("g1", "cancelled")
    assert isinstance(done, RunCompleted)


def test_cancel_comes_before_the_budget() -> None:
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")),
        CancelRequested(),
        config=quiet(budgets=Budgets(max_steps=1)),
    )
    done = appended(state)[-1]
    assert isinstance(done, RunCompleted)
    assert done.status == "cancelled"


# ---- rule 3: budget used up


@pytest.mark.parametrize(
    ("budgets", "kind"),
    [
        (Budgets(max_steps=1), "max_steps"),
        (Budgets(max_tokens=50), "max_tokens"),
        (Budgets(max_seconds=60), "max_seconds"),
    ],
)
def test_a_used_up_budget_ends_the_run_before_any_pending_call(budgets: Budgets, kind: str) -> None:
    usage = Usage(prompt_tokens=40, completion_tokens=10)
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py"), usage=usage),
        config=quiet(budgets=budgets),
    )
    closed, done = appended(state, after_s=60)
    assert isinstance(done, RunCompleted)
    assert done.error is not None
    assert (done.status, done.error.kind) == ("budget_exhausted", kind)
    assert (done.steps, done.usage, done.duration_ms) == (1, usage, 60_000)
    assert closed == ToolCompleted(call_id="c1", ok=False, error=done.error)


def test_a_final_answer_on_the_last_allowed_step_completes_the_run() -> None:
    state = running(*model_step("g1", text="All done."), config=quiet(budgets=Budgets(max_steps=1)))
    (done,) = appended(state)
    assert isinstance(done, RunCompleted)
    assert (done.status, done.final_text, done.error) == ("completed", "All done.", None)


def test_a_budget_with_room_left_does_not_end_the_run() -> None:
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")),
        config=quiet(budgets=Budgets(max_steps=2, max_tokens=50, max_seconds=60)),
    )
    assert isinstance(decided(state, after_s=59), RunTool)


def test_time_spent_waiting_for_an_approval_does_not_count_against_the_time_budget() -> None:
    state = running(
        *model_step("g1", call("c1", "write_file", path="a.py"), decision="ask"),
        ApprovalRequested(call_id="c1", summary="write a.py"),
        config=quiet(budgets=Budgets(max_seconds=60)),
    )
    an_hour_later = then(state, ApprovalResolved(call_id="c1", decision="allow"), after_s=3600)
    assert an_hour_later.run is not None
    assert an_hour_later.run.waited_s == 3600
    assert isinstance(decided(an_hour_later, after_s=3659), RunTool)
    done = appended(an_hour_later, after_s=3660)[-1]
    assert isinstance(done, RunCompleted)
    assert (done.status, done.duration_ms) == ("budget_exhausted", 3_660_000)


# ---- rule 4: a tool call is pending


def test_an_invalid_call_is_closed_with_the_reason_it_is_invalid() -> None:
    state = running(*model_step("g1", bad_call("c1")))
    assert appended(state) == (ToolCompleted(call_id="c1", ok=False, error=bad_call("c1").invalid),)


def test_a_denied_call_is_closed_as_denied() -> None:
    state = running(*model_step("g1", call("c1", "write_file", path="a.py"), decision="deny"))
    (closed,) = appended(state)
    assert isinstance(closed, ToolCompleted)
    assert closed.error is not None
    assert (closed.ok, closed.error.kind) == (False, "denied")


def three_calls_needing_approval() -> SessionState:
    return running(
        *model_step(
            "g1",
            call("c1", "write_file", path="a.py"),
            call("c2", "write_file", path="b.py"),
            call("c3", "run", command="make"),
            decision="ask",
        )
    )


def waiting_for_approval() -> SessionState:
    state = three_calls_needing_approval()
    return then(state, *appended(state))


def test_every_unresolved_approval_is_requested_and_then_the_run_waits() -> None:
    state = three_calls_needing_approval()
    requests = appended(state)
    assert [(type(request), request.call_id) for request in requests] == [
        (ApprovalRequested, "c1"),
        (ApprovalRequested, "c2"),
        (ApprovalRequested, "c3"),
    ]
    assert decided(then(state, *requests)) == Wait()


def test_approval_requests_describe_the_call() -> None:
    state = running(*model_step("g1", call("c1", "write_file", path="a.py"), decision="ask"))
    assert appended(state) == (
        ApprovalRequested(call_id="c1", summary='write_file({"path":"a.py"})'),
    )


def test_an_approved_call_runs_and_the_next_one_still_waits() -> None:
    state = then(waiting_for_approval(), ApprovalResolved(call_id="c1", decision="allow"))
    first = ToolCall(call_id="c1", name="write_file", args={"path": "a.py"})
    assert decided(state) == RunTool(first, attempt=1)
    state = then(state, ToolStarted(call_id="c1"), ToolCompleted(call_id="c1", ok=True))
    assert decided(state) == Wait()


def test_a_call_the_user_denies_is_closed_with_what_they_said() -> None:
    denial = ApprovalResolved(call_id="c1", decision="deny", note="not that file")
    (closed,) = appended(then(waiting_for_approval(), denial))
    assert closed == ToolCompleted(
        call_id="c1",
        ok=False,
        error=ErrorInfo(
            kind="denied", message="The user did not allow this call. They said: not that file"
        ),
    )


def test_approval_for_the_session_releases_the_other_calls_of_that_tool() -> None:
    grant = ApprovalResolved(call_id="c1", decision="allow", scope="session")
    state = then(
        waiting_for_approval(),
        grant,
        ToolStarted(call_id="c1"),
        ToolCompleted(call_id="c1", ok=True),
    )
    second = ToolCall(call_id="c2", name="write_file", args={"path": "b.py"})
    assert decided(state) == RunTool(second, attempt=1)
    state = then(state, ToolStarted(call_id="c2"), ToolCompleted(call_id="c2", ok=True))
    assert decided(state) == Wait()  # `run` was not granted


def test_pending_calls_run_one_at_a_time_in_the_models_order() -> None:
    state = running(
        *model_step(
            "g1", call("c1", "read_file", path="a.py"), call("c2", "read_file", path="b.py")
        )
    )
    first = decided(state)
    assert isinstance(first, RunTool)
    assert first.call.call_id == "c1"
    state = then(state, ToolStarted(call_id="c1"), ToolCompleted(call_id="c1", ok=True))
    second = decided(state)
    assert isinstance(second, RunTool)
    assert second.call.call_id == "c2"


def test_an_idempotent_call_cut_short_by_a_crash_runs_again() -> None:
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")), ToolStarted(call_id="c1")
    )
    again = ToolCall(call_id="c1", name="read_file", args={"path": "a.py"})
    assert decided(state) == RunTool(again, attempt=2)


def test_a_call_that_is_not_idempotent_is_closed_as_interrupted_after_a_crash() -> None:
    state = running(*model_step("g1", call("c1", "run", command="make")), ToolStarted(call_id="c1"))
    assert appended(state) == (
        ToolCompleted(
            call_id="c1",
            ok=False,
            error=ErrorInfo(
                kind="interrupted",
                message=(
                    "The harness restarted while this ran. Its effect is unknown; inspect the "
                    "workspace before retrying."
                ),
            ),
        ),
    )


def test_a_call_that_was_running_at_three_crashes_is_not_tried_again() -> None:
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")),
        ToolStarted(call_id="c1", attempt=3),
    )
    (closed,) = appended(state)
    assert isinstance(closed, ToolCompleted)
    assert closed.error is not None
    assert closed.error.kind == "interrupted"


def test_a_log_cut_before_the_permission_decisions_gets_them_first() -> None:
    proposed = (call("c1", "write_file", path="a.py"), call("c2", "read_file", path="b.py"))
    state = running(
        model_requested("g1"),
        ModelCompleted(call_id="g1", calls=proposed),
        config=quiet(permission_mode="readonly"),
    )
    assert appended(state) == (
        ToolRequested(call=proposed[0].call, model_call_id="g1", decision="deny", rule="readonly"),
        ToolRequested(
            call=proposed[1].call, model_call_id="g1", decision="allow", rule="not_mutating"
        ),
    )


def test_a_call_to_a_tool_that_no_longer_exists_is_closed() -> None:
    (closed,) = appended(running(*model_step("g1", call("c1", "browse", url="x"))))
    assert isinstance(closed, ToolCompleted)
    assert closed.error is not None
    assert closed.error.kind == "unknown_tool"


# ---- rule 5: the last model step asked for nothing


def test_an_answer_with_no_checks_completes_the_run_unverified() -> None:
    usage = Usage(prompt_tokens=7, completion_tokens=3)
    state = running(*model_step("g1", text="All done.", usage=usage))
    assert appended(state, after_s=2) == (
        RunCompleted(
            run_id="run_1",
            status="completed",
            final_text="All done.",
            verified=None,
            steps=1,
            usage=usage,
            duration_ms=2000,
        ),
    )


@pytest.mark.parametrize(
    "unusable",
    [
        ModelCompleted(call_id="g1", text="  "),
        ModelCompleted(
            call_id="g1",
            text="{'tool': ",
            parse_error=ErrorInfo(kind="bad_json", message="unexpected end of input"),
        ),
    ],
)
def test_an_empty_or_unreadable_step_gets_a_note_and_another_model_call(
    unusable: ModelCompleted,
) -> None:
    state = running(model_requested("g1"), unusable)
    (note,) = appended(state)
    assert isinstance(note, GuardIntervened)
    assert note.kind == "empty_output"
    assert decided(then(state, note)) == CallModel()


def test_checks_run_one_by_one_and_all_passing_completes_the_run_verified() -> None:
    state = checked(*model_step("g1", text="Done."))
    assert decided(state) == RunCheck(TESTS)
    state = then(state, CheckCompleted(name="tests", ok=True, exit_code=0))
    assert decided(state) == RunCheck(LINT)
    state = then(state, CheckCompleted(name="lint", ok=True, exit_code=0))
    (done,) = appended(state)
    assert isinstance(done, RunCompleted)
    assert (done.status, done.verified, done.final_text) == ("completed", True, "Done.")


def test_a_failed_check_sends_the_model_back_with_the_failing_output() -> None:
    state = checked(
        *model_step("g1", text="Done."),
        CheckCompleted(name="tests", ok=False, exit_code=1, output="FAILED test_x - assert 1 == 2"),
        CheckCompleted(name="lint", ok=True, exit_code=0),
    )
    (note,) = appended(state)
    assert isinstance(note, GuardIntervened)
    assert note.kind == "check_failed"
    assert "tests: `pytest -q` (exit code 1)\nFAILED test_x - assert 1 == 2" in note.note
    assert "lint" not in note.note
    assert note.detail == {"round": 1, "failed": ["tests"]}
    state = then(state, note)
    assert decided(state) == CallModel()
    assert decided(then(state, *model_step("g2", text="Fixed."))) == RunCheck(TESTS)


def test_a_failed_check_that_printed_nothing_is_still_explained_by_its_command() -> None:
    state = checked(
        *model_step("g1", text="Done."),
        CheckCompleted(name="tests", ok=True, exit_code=0),
        CheckCompleted(name="lint", ok=False, exit_code=1, output="  \n"),
    )
    (note,) = appended(state)
    assert isinstance(note, GuardIntervened)
    assert "lint: `ruff check .` (exit code 1)\n(the command printed nothing)" in note.note


def test_checks_that_still_fail_after_the_allowed_rounds_complete_the_run_unverified() -> None:
    failing = [
        CheckCompleted(name="tests", ok=False, exit_code=1, output="FAILED"),
        CheckCompleted(name="lint", ok=True, exit_code=0),
    ]
    state = checked(
        *model_step("g1", text="Done."), config=quiet(budgets=Budgets(max_check_rounds=1))
    )
    state = then(state, *failing)
    state = then(state, *appended(state), *model_step("g2", text="Done again."), *failing)
    (done,) = appended(state)
    assert isinstance(done, RunCompleted)
    assert (done.status, done.verified, done.final_text) == ("completed", False, "Done again.")


def test_checks_are_skipped_when_completion_is_not_verified() -> None:
    features = Features(env_brief=False, verify_completion=False)
    (done,) = appended(checked(*model_step("g1", text="Done."), config=quiet(features)))
    assert isinstance(done, RunCompleted)
    assert (done.status, done.verified) == ("completed", None)


ASKED = "Write the sum to `answer.txt`."
MISSING = FilesProbed(names=("answer.txt",), missing=("answer.txt",))


def test_the_files_the_request_names_are_looked_for_once_before_the_checks_run() -> None:
    state = checked(*model_step("g1", text="8"), text=ASKED)
    assert decided(state) == ProbeFiles(("answer.txt",))
    assert decided(then(state, FilesProbed(names=("answer.txt",)))) == RunCheck(TESTS)


def test_a_missing_file_sends_the_model_back_once_and_the_next_answer_goes_on_to_the_checks() -> (
    None
):
    state = checked(*model_step("g1", text="8"), MISSING, text=ASKED)
    (note,) = appended(state)
    assert note == GuardIntervened(
        kind="missing_file",
        note=(
            "The request names `answer.txt`, and no file exists at that path in the workspace. "
            "If the request asks for that file, create it now. Then give your final answer again."
        ),
        detail={"missing": ["answer.txt"]},
    )
    state = then(state, note)
    assert decided(state) == CallModel()
    assert decided(then(state, *model_step("g2", text="It is 8."))) == RunCheck(TESTS)


def test_the_note_says_where_files_of_a_missing_files_name_are() -> None:
    probed = FilesProbed(
        names=("SHA256SUMS", "out/a.txt", "b.txt"),
        missing=("SHA256SUMS", "out/a.txt", "b.txt"),
        found={"SHA256SUMS": ("release/SHA256SUMS",), "out/a.txt": ("a.txt", "x/a.txt")},
    )
    text = "Create `SHA256SUMS`, `out/a.txt` and `b.txt`."
    (note,) = appended(checked(*model_step("g1", text="Ok."), probed, text=text))
    assert isinstance(note, GuardIntervened)
    assert note.note.splitlines() == [
        "The request names `SHA256SUMS`, and no file exists at that path in the workspace. "
        "A file of that name exists at `release/SHA256SUMS`. "
        "If the request asks for that file, create it now.",
        "The request names `out/a.txt`, and no file exists at that path in the workspace. "
        "Files of that name exist at `a.txt` and `x/a.txt`. "
        "If the request asks for that file, create it now.",
        "The request names `b.txt`, and no file exists at that path in the workspace. "
        "If the request asks for that file, create it now.",
        "Then give your final answer again.",
    ]
    assert note.detail == {"missing": ["SHA256SUMS", "out/a.txt", "b.txt"]}


def test_files_the_references_hold_are_not_looked_for() -> None:
    wrote = (
        *model_step("g1", call("c1", "write_file", path="answer.txt", content="8")),
        ToolStarted(call_id="c1"),
        ToolCompleted(call_id="c1", ok=True, refs=(Ref(kind="file", value="answer.txt"),)),
        *model_step("g2", text="Done."),
    )
    assert decided(checked(*wrote, text="Fix `a.py`, write `answer.txt`.")) == ProbeFiles(("a.py",))
    assert decided(checked(*wrote, text=ASKED)) == RunCheck(TESTS)


@pytest.mark.parametrize(
    "config",
    [
        quiet(Features(env_brief=False, named_files=False)),
        quiet(budgets=Budgets(max_steps=1)),  # no step is left to make the file in
    ],
)
def test_no_look_when_the_switch_is_off_or_no_step_is_left(config: SessionConfig) -> None:
    state = checked(*model_step("g1", text="8"), config=config, text=ASKED)
    assert decided(state) == RunCheck(TESTS)


def test_a_missing_file_gets_no_note_when_no_step_is_left() -> None:
    config = quiet(budgets=Budgets(max_steps=1))
    state = checked(*model_step("g1", text="8"), MISSING, config=config, text=ASKED)
    assert decided(state) == RunCheck(TESTS)


def test_a_request_that_names_no_file_is_concluded_as_before() -> None:
    state = checked(*model_step("g1", text="Reading."), text="What is `cache.get` for?")
    assert state.run is not None
    assert state.run.named == ()
    assert decided(state) == RunCheck(TESTS)


# ---- rule 6: otherwise call the model, after the pre-steps


def test_nothing_else_to_settle_means_a_model_call() -> None:
    assert decided(running()) == CallModel()


def test_a_model_call_with_no_result_is_closed_as_interrupted_and_not_counted() -> None:
    state = running(model_requested("g1"))
    (closed,) = appended(state)
    assert isinstance(closed, ModelFailed)
    assert (closed.call_id, closed.error.kind) == ("g1", "interrupted")
    assert decided(then(state, closed)) == CallModel()


def test_the_first_run_starts_with_a_workspace_listing() -> None:
    state = running(config=SessionConfig())
    assert decided(state) == Brief()
    listing = ToolCall(call_id="call_1", name="list_files", args={"path": ".", "depth": 2})
    state = then(state, ToolRequested(call=listing, origin="harness", rule="harness"))
    assert decided(state) == RunTool(listing, attempt=1)
    state = then(state, ToolStarted(call_id="call_1"), ToolCompleted(call_id="call_1", ok=True))
    assert decided(state) == CallModel()


def test_a_later_run_gets_no_listing() -> None:
    state = running(config=SessionConfig(features=Features(env_brief=True)))
    state = then(
        state,
        RunCompleted(run_id="run_1", status="cancelled"),
        UserMessage(message_id="m2", text="again"),
        RunStarted(run_id="run_2"),
        MessageDelivered(message_id="m2"),
    )
    assert decided(state) == CallModel()


def test_no_listing_without_the_tool_for_it() -> None:
    specs = {name: spec for name, spec in SPECS.items() if name != "list_files"}
    assert decide(running(config=SessionConfig()), now=T0, specs=specs) == CallModel()


def test_next_step_and_interrupt_messages_are_delivered_before_the_call() -> None:
    state = running(
        UserMessage(message_id="m2", text="later", delivery="after_turn"),
        UserMessage(message_id="m3", text="soon", delivery="next_step"),
        UserMessage(message_id="m4", text="now", delivery="interrupt"),
    )
    assert appended(state) == (
        MessageDelivered(message_id="m3"),
        MessageDelivered(message_id="m4"),
    )
    state = then(state, *appended(state))
    assert decided(state) == CallModel()
    assert [message.message_id for message in state.queued] == ["m2"]


def test_a_run_cut_before_its_messages_were_delivered_takes_them() -> None:
    state = fold(
        log(
            SessionCreated(config=quiet()),
            UserMessage(message_id="m1", text="go"),
            RunStarted(run_id="run_1"),
        )
    )
    assert appended(state) == (MessageDelivered(message_id="m1"),)


@pytest.mark.parametrize(("failures", "backoff_s"), [(1, 0.5), (2, 1.0), (3, 2.0)])
def test_a_retryable_fault_is_retried_with_growing_backoff(failures: int, backoff_s: float) -> None:
    faults = [ModelFailed(call_id=f"g{n}", error=FLAKY) for n in range(failures)]
    assert decided(running(*faults)) == CallModel(backoff_s=backoff_s)


def test_a_fourth_fault_in_a_row_fails_the_run() -> None:
    (done,) = appended(running(*[ModelFailed(call_id=f"g{n}", error=FLAKY) for n in range(4)]))
    assert isinstance(done, RunCompleted)
    assert (done.status, done.error) == ("failed", FLAKY)


def test_a_fault_that_cannot_be_retried_fails_the_run_at_once() -> None:
    fatal = ErrorInfo(kind="http_400", message="the request is malformed")
    (done,) = appended(running(ModelFailed(call_id="g1", error=fatal)))
    assert isinstance(done, RunCompleted)
    assert (done.status, done.error) == ("failed", fatal)


def test_a_completed_step_resets_the_fault_count() -> None:
    state = running(
        *[ModelFailed(call_id=f"g{n}", error=FLAKY) for n in range(3)],
        *model_step("g3", call("c1", "read_file", path="a.py")),
        ToolStarted(call_id="c1"),
        ToolCompleted(call_id="c1", ok=True),
        ModelFailed(call_id="g4", error=FLAKY),
    )
    assert decided(state) == CallModel(backoff_s=0.5)

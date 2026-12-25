"""`fold` and `apply`: pure, total over any log, and the same whether a log is read in one go
or resumed from the middle."""

from __future__ import annotations

from functools import reduce

from engine_kit import SPECS, T0, call, log, model_requested, model_step, running
from hypothesis import given, settings
from hypothesis import strategies as st

from singletree.engine.decide import Append, decide
from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    CancelRequested,
    Check,
    CheckCompleted,
    ContextCompacted,
    ErrorInfo,
    Event,
    GuardIntervened,
    MessageDelivered,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    ProposedCall,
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
    WorkspaceSnapshotted,
)
from singletree.protocols import AssistantStep, Summary, ToolOutcome, UserTurn
from singletree.state import SessionState, apply, fold

# Ids come from small pools so that generated events refer to each other often.
_CALL_IDS = st.sampled_from(["c1", "c2", "c3"])
_MESSAGE_IDS = st.sampled_from(["m1", "m2"])
_MODEL_CALL_IDS = st.sampled_from(["g1", "g2"])
_ERRORS = st.builds(
    ErrorInfo,
    kind=st.sampled_from(["interrupted", "timeout"]),
    message=st.just("it broke"),
    retryable=st.booleans(),
)
_TOOL_CALLS = st.builds(
    ToolCall,
    call_id=_CALL_IDS,
    name=st.sampled_from(["read_file", "write_file", "run", "no_such_tool"]),
    args=st.fixed_dictionaries({"path": st.sampled_from(["a.py", ".singletree/x"])}),
)
_PROPOSED = st.builds(ProposedCall, call=_TOOL_CALLS, invalid=st.none() | _ERRORS)
_CHECKS = st.builds(Check, name=st.sampled_from(["tests", "lint"]), command=st.just("true"))
_EVENTS = st.one_of(
    st.builds(
        UserMessage,
        message_id=_MESSAGE_IDS,
        text=st.sampled_from(["", "do it"]),
        delivery=st.sampled_from(["after_turn", "next_step", "interrupt"]),
        checks=st.lists(_CHECKS, max_size=2).map(tuple),
    ),
    st.builds(MessageDelivered, message_id=_MESSAGE_IDS),
    st.builds(RunStarted, run_id=st.just("run_1")),
    st.builds(
        ModelRequested,
        call_id=_MODEL_CALL_IDS,
        run_id=st.just("run_1"),
        step=st.just(1),
        endpoint=st.just("default"),
        model=st.just("test"),
        protocol=st.just("native"),
        enforced=st.just(False),
        system_digest=st.just(""),
        tools_digest=st.just(""),
        messages_digest=st.just(""),
        est_prompt_tokens=st.integers(0, 40),
    ),
    st.builds(
        ModelCompleted,
        call_id=_MODEL_CALL_IDS,
        text=st.sampled_from(["", "done"]),
        calls=st.lists(_PROPOSED, max_size=2).map(tuple),
        usage=st.builds(Usage, prompt_tokens=st.integers(0, 40)),
        parse_error=st.none() | _ERRORS,
    ),
    st.builds(ModelFailed, call_id=_MODEL_CALL_IDS, error=_ERRORS),
    st.builds(
        ToolRequested,
        call=_TOOL_CALLS,
        origin=st.sampled_from(["model", "harness"]),
        decision=st.sampled_from(["allow", "ask", "deny"]),
    ),
    st.builds(ApprovalRequested, call_id=_CALL_IDS, summary=st.just("a call")),
    st.builds(
        ApprovalResolved,
        call_id=_CALL_IDS,
        decision=st.sampled_from(["allow", "deny"]),
        scope=st.sampled_from(["once", "session"]),
    ),
    st.builds(ToolStarted, call_id=_CALL_IDS, attempt=st.integers(1, 4)),
    st.builds(
        ToolCompleted,
        call_id=_CALL_IDS,
        ok=st.booleans(),
        output=st.sampled_from(["", "short", "long " * 40]),
        error=st.none() | _ERRORS,
        refs=st.lists(
            st.builds(Ref, kind=st.just("file"), value=st.sampled_from(["a.py", "b.py"])),
            max_size=2,
        ).map(tuple),
    ),
    st.builds(WorkspaceSnapshotted, snapshot_id=st.sampled_from(["snap_1", "snap_2", None])),
    st.builds(
        ContextCompacted,
        strategy=st.just("elide"),
        elided_call_ids=st.lists(_CALL_IDS, max_size=2).map(tuple),
        tokens_before=st.just(2),
        tokens_after=st.just(1),
    ),
    st.builds(
        ContextCompacted,
        strategy=st.just("summarize"),
        summary=st.just("what happened"),
        summarized_upto_seq=st.integers(0, 40),
        tokens_before=st.just(2),
        tokens_after=st.just(1),
    ),
    st.builds(
        GuardIntervened,
        kind=st.sampled_from(["stall", "repair_limit", "check_failed", "empty_output"]),
        note=st.just("a note"),
        detail=st.sampled_from([{}, {"final_only": True}]),
    ),
    st.builds(CheckCompleted, name=st.sampled_from(["tests", "lint"]), ok=st.booleans()),
    st.builds(CancelRequested),
    st.builds(
        RunCompleted,
        run_id=st.just("run_1"),
        status=st.sampled_from(["completed", "failed", "cancelled"]),
    ),
)
_OPENING = [
    UserMessage(message_id="m1", text="do it", checks=(Check(name="tests", command="true"),)),
    RunStarted(run_id="run_1"),
    MessageDelivered(message_id="m1"),
]


@st.composite
def logs(draw: st.DrawFn) -> list[Event]:
    """Any sequence of events, valid or not. Half of them open a run first, so the events
    that only mean something inside a run are exercised."""
    opening = _OPENING if draw(st.booleans()) else []
    rest = draw(st.lists(_EVENTS, max_size=40))
    return log(SessionCreated(config=SessionConfig()), *opening, *rest)


@given(logs(), st.data())
@settings(max_examples=300, deadline=None)
def test_fold_of_a_log_equals_applying_its_tail_to_the_fold_of_its_head(
    events: list[Event], data: st.DataObject
) -> None:
    cut = data.draw(st.integers(0, len(events)))
    assert reduce(apply, events[cut:], fold(events[:cut])) == fold(events)


@given(logs())
@settings(max_examples=200, deadline=None)
def test_fold_is_pure(events: list[Event]) -> None:
    before = [event.model_dump_json() for event in events]
    first = fold(events)
    assert fold(iter(events)) == first
    assert [event.model_dump_json() for event in events] == before
    assert first.seq == len(events)


@given(logs())
@settings(max_examples=300, deadline=None)
def test_decide_is_pure_and_its_bookkeeping_always_comes_to_an_end(events: list[Event]) -> None:
    state = fold(events)
    for _ in range(200):
        effect = decide(state, now=T0, specs=SPECS)
        assert effect == decide(state, now=T0, specs=SPECS)
        if not isinstance(effect, Append):
            return
        for data in effect.events:
            state = apply(state, Event(session_id="ses_test", seq=state.seq + 1, ts=T0, data=data))
    raise AssertionError("decide kept appending without getting anywhere")


def test_an_empty_log_folds_to_the_initial_state() -> None:
    assert fold([]) == SessionState()


def test_state_holds_what_the_log_says_about_an_open_run() -> None:
    config = SessionConfig(permission_mode="ask")
    state = running(
        *model_step("g1", call("c1", "write_file", path="a.py"), decision="ask"),
        ApprovalRequested(call_id="c1", summary="write a.py"),
        ApprovalResolved(call_id="c1", decision="allow", scope="session"),
        ToolStarted(call_id="c1"),
        ToolCompleted(
            call_id="c1", ok=True, output="wrote", refs=(Ref(kind="file", value="a.py"),)
        ),
        WorkspaceSnapshotted(snapshot_id="snap_1", call_id="c1"),
        UserMessage(message_id="m2", text="also this"),
        CancelRequested(),
        config=config,
    )

    assert state.config == config
    assert state.transcript == (
        UserTurn(message_id="m1", text="go"),
        AssistantStep(
            call_id="g1", calls=(ToolCall(call_id="c1", name="write_file", args={"path": "a.py"}),)
        ),
        ToolOutcome(call_id="c1", name="write_file", ok=True, output="wrote"),
    )
    assert [message.message_id for message in state.queued] == ["m2"]
    assert state.run is not None
    assert (state.run.run_id, state.run.steps, state.run.started_at) == ("run_1", 1, T0)
    assert state.run.calls == ()
    assert state.refs == {"file": ("a.py",)}
    assert state.grants == {"write_file"}
    assert state.cancel_requested
    assert state.last_snapshot_id == "snap_1"
    assert state.seq == 14


def test_a_failed_call_shows_the_model_its_error_message() -> None:
    problem = ErrorInfo(kind="timeout", message="read_file did not finish within 5 s.")
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")),
        ToolCompleted(call_id="c1", ok=False, error=problem),
    )
    assert state.transcript[-1] == ToolOutcome(
        call_id="c1", name="read_file", ok=False, output=problem.message
    )


def test_a_result_for_a_call_that_is_not_open_changes_nothing() -> None:
    before = running(*model_step("g1", text="hello"))
    stray = ToolCompleted(call_id="c9", ok=True, output="from nowhere")
    after = apply(before, Event(session_id="ses_test", seq=before.seq + 1, ts=T0, data=stray))
    assert (after.transcript, after.run) == (before.transcript, before.run)


def test_a_cancel_with_no_run_open_does_not_stop_the_next_run() -> None:
    state = fold(log(SessionCreated(config=SessionConfig()), CancelRequested()))
    assert not state.cancel_requested


def test_chars_per_token_follows_the_usage_the_server_reports() -> None:
    state = running(
        model_requested("g1", est_prompt_tokens=100),
        ModelCompleted(call_id="g1", text="hi", usage=Usage(prompt_tokens=140)),
    )
    assert state.chars_per_token == 3.5 * 100 / 140
    unreported = running(
        model_requested("g1", est_prompt_tokens=100), ModelCompleted(call_id="g1", text="hi")
    )
    assert unreported.chars_per_token == 3.5


def test_eliding_replaces_the_output_and_keeps_the_call() -> None:
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")),
        ToolCompleted(call_id="c1", ok=True, output="x" * 500),
        ContextCompacted(
            strategy="elide", elided_call_ids=("c1",), tokens_before=9, tokens_after=5
        ),
    )
    outcome = state.transcript[-1]
    assert isinstance(outcome, ToolOutcome)
    assert outcome.elided
    assert outcome.output == (
        "[output removed to save context: 500 chars. Run the tool again to see it.]"
    )
    assert isinstance(state.transcript[-2], AssistantStep)


def test_summarising_replaces_old_steps_and_keeps_what_the_user_said() -> None:
    state = running(
        *model_step("g1", call("c1", "read_file", path="a.py")),
        ToolCompleted(call_id="c1", ok=True, output="contents"),
        UserMessage(message_id="m2", text="use tabs", delivery="next_step"),
        MessageDelivered(message_id="m2"),
        *model_step("g2", call("c2", "read_file", path="b.py")),
        ToolCompleted(call_id="c2", ok=True, output="more"),
        ContextCompacted(
            strategy="summarize",
            summary="Read a.py.",
            summarized_upto_seq=10,
            tokens_before=9,
            tokens_after=5,
        ),
    )
    assert state.transcript == (
        UserTurn(message_id="m1", text="go"),
        UserTurn(message_id="m2", text="use tabs"),
        Summary(text="Read a.py."),
        AssistantStep(
            call_id="g2", calls=(ToolCall(call_id="c2", name="read_file", args={"path": "b.py"}),)
        ),
        ToolOutcome(call_id="c2", name="read_file", ok=True, output="more"),
    )

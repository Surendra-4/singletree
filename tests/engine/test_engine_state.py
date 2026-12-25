"""`fold`, `advance` and `apply`: pure, total over any log, the same whether a log is read in one
go or resumed from the middle, and no slower per event for a long log than for a short one."""

from __future__ import annotations

import time
from functools import reduce

from engine_kit import SPECS, T0, call, log, model_requested, model_step, running, then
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
    EventData,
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
from singletree.state import Entry, SessionState, advance, apply, elided, fold, summarized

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


# ---- one pass, whatever the log holds

_COMPACTING = st.one_of(
    st.builds(UserMessage, message_id=_MESSAGE_IDS, text=st.just("do it")),
    st.builds(MessageDelivered, message_id=_MESSAGE_IDS),
    st.builds(ToolRequested, call=_TOOL_CALLS, origin=st.just("harness")),
    st.builds(ToolCompleted, call_id=_CALL_IDS, ok=st.booleans(), output=st.just("long " * 40)),
    st.builds(GuardIntervened, kind=st.just("repair_limit"), note=st.just("a note")),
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
        summary=st.sampled_from(["first", "second"]),
        summarized_upto_seq=st.integers(-1, 80),
        tokens_before=st.just(2),
        tokens_after=st.just(1),
    ),
)


@st.composite
def compacting_logs(draw: st.DrawFn) -> list[Event]:
    """Logs of an open run in which every third event or so rewrites the transcript."""
    rest = draw(st.lists(_COMPACTING, max_size=60))
    return log(SessionCreated(config=SessionConfig()), *_OPENING, *rest)


def compacted(entries: tuple[Entry, ...], data: ContextCompacted) -> tuple[Entry, ...]:
    """What one compaction makes of a transcript, by the functions that define it."""
    if data.strategy == "elide":
        return elided(entries, data.elided_call_ids)
    if data.summary is None or data.summarized_upto_seq is None:
        return entries
    return summarized(entries, data.summarized_upto_seq, data.summary)


@given(logs(), st.lists(st.integers(0, 44), max_size=3))
@settings(max_examples=300, deadline=None)
def test_advancing_through_a_log_in_pieces_gives_its_fold(
    events: list[Event], cuts: list[int]
) -> None:
    state, start = SessionState(), 0
    for cut in [*sorted(cuts), len(events)]:
        state = advance(state, events[start:cut])
        start = max(start, cut)
    assert state == fold(events)


@given(compacting_logs())
@settings(max_examples=300, deadline=None)
def test_compactions_folded_in_one_pass_are_the_ones_elided_and_summarized_define(
    events: list[Event],
) -> None:
    state = SessionState()
    for event in events:
        before = state.entries
        state = apply(state, event)
        if isinstance(event.data, ContextCompacted):
            assert state.entries == compacted(before, event.data)
    assert fold(events) == state


def test_a_delivery_takes_the_oldest_queued_message_with_that_id() -> None:
    state = fold(
        log(
            SessionCreated(config=SessionConfig()),
            UserMessage(message_id="m1", text="one"),
            UserMessage(message_id="m2", text="other"),
            UserMessage(message_id="m1", text="two"),
            MessageDelivered(message_id="m1"),
            MessageDelivered(message_id="m9"),
        )
    )
    assert [message.text for message in state.queued] == ["other", "two"]
    assert state.transcript == (UserTurn(message_id="m1", text="one"),)


def test_a_message_the_log_holds_twice_as_one_object_is_delivered_once() -> None:
    twice = UserMessage(message_id="m1", text="one")
    state = fold(
        log(SessionCreated(config=SessionConfig()), twice, twice, MessageDelivered(message_id="m1"))
    )
    assert state.queued == ()
    assert state.transcript == (UserTurn(message_id="m1", text="one"),)


def test_what_the_log_says_about_a_call_id_holds_for_every_pending_call_with_it() -> None:
    same = call("c1", "write_file", path="a.py")
    state = running(
        *model_step("g1", same, same, decision="ask"),
        ApprovalRequested(call_id="c1", summary="write a.py"),
        ApprovalResolved(call_id="c1", decision="allow"),
        ToolStarted(call_id="c1", attempt=2),
        ModelCompleted(call_id="g2", calls=(same,)),
    )
    assert state.run is not None
    assert [
        (pending.decision, pending.approval_requested, pending.attempt, pending.resolution)
        for pending in state.run.calls
    ] == [
        ("ask", True, 2, ApprovalResolved(call_id="c1", decision="allow")),
        ("ask", True, 2, ApprovalResolved(call_id="c1", decision="allow")),
        (None, False, 0, None),
    ]
    one_done = then(state, ToolCompleted(call_id="c1", ok=True, output="wrote"))
    assert one_done.run is not None
    assert [pending.attempt for pending in one_done.run.calls] == [2, 0]


def test_a_later_message_restates_a_check_in_its_first_place() -> None:
    state = running(
        UserMessage(
            message_id="m2",
            text="and lint",
            delivery="next_step",
            checks=(Check(name="lint", command="ruff"), Check(name="tests", command="pytest -x")),
        ),
        MessageDelivered(message_id="m2"),
        UserMessage(
            message_id="m3",
            text="quieter",
            delivery="next_step",
            checks=(Check(name="lint", command="ruff -q"),),
        ),
        MessageDelivered(message_id="m3"),
    )
    assert state.run is not None
    assert [(check.name, check.command) for check in state.run.checks] == [
        ("lint", "ruff -q"),
        ("tests", "pytest -x"),
    ]
    assert state.run.messages == 3


def test_references_are_kept_per_kind_in_the_order_they_were_first_shown() -> None:
    def listed(call_id: str, *refs: tuple[str, str]) -> list[EventData]:
        listing = ToolCall(call_id=call_id, name="list_files", args={})
        return [
            ToolRequested(call=listing, origin="harness"),
            ToolCompleted(
                call_id=call_id, ok=True, refs=tuple(Ref(kind=k, value=v) for k, v in refs)
            ),
        ]

    state = running(
        *listed("h1", ("file", "b.py"), ("dir", "src"), ("file", "a.py"), ("file", "b.py")),
        *listed("h2", ("url", "x"), ("file", "a.py"), ("file", "c.py")),
    )
    assert state.refs == {"file": ("b.py", "a.py", "c.py"), "dir": ("src",), "url": ("x",)}
    assert list(state.refs) == ["file", "dir", "url"]


def _long_logs(size: int) -> dict[str, list[Event]]:
    """Logs of about `size` events, each of a shape that once cost its length squared: every
    event made a new copy of something that grows with the log."""
    half = size // 2
    opening = _OPENING
    one_id = tuple(call("same", "run") for _ in range(half))
    own_ids = tuple(call(f"c{n}", f"tool_{n}") for n in range(half))
    summaries = [
        ContextCompacted(
            strategy="summarize",
            summary="so far",
            summarized_upto_seq=size if n % 2 else 2,
            tokens_before=2,
            tokens_after=1,
        )
        for n in range(size // 3)
    ]
    shapes: dict[str, list[EventData]] = {
        "messages nobody read": [UserMessage(message_id=f"q{n}", text="hi") for n in range(size)],
        "a long queue delivered": [
            *[UserMessage(message_id=f"q{n}", text="hi") for n in range(half)],
            RunStarted(run_id="run_1"),
            *[MessageDelivered(message_id=f"q{n}") for n in range(half)],
        ],
        "one message id many times": [
            *[UserMessage(message_id="q", text="hi") for _ in range(half)],
            RunStarted(run_id="run_1"),
            *[MessageDelivered(message_id="q") for _ in range(half)],
        ],
        "a check per message": [
            *[
                UserMessage(
                    message_id=f"q{n}", text="hi", checks=(Check(name=f"k{n}", command="true"),)
                )
                for n in range(half)
            ],
            RunStarted(run_id="run_1"),
            *[MessageDelivered(message_id=f"q{n}") for n in range(half)],
        ],
        "many pending calls with one id": [
            *opening,
            ModelCompleted(call_id="g1", calls=one_id),
            *[ToolStarted(call_id="same", attempt=n + 1) for n in range(half)],
        ],
        "many pending calls finished newest first": [
            *opening,
            ModelCompleted(call_id="g1", calls=own_ids),
            *[ToolCompleted(call_id=f"c{n}", ok=True) for n in reversed(range(half))],
        ],
        "a session grant per tool": [
            *opening,
            ModelCompleted(call_id="g1", calls=own_ids),
            *[
                ApprovalResolved(call_id=f"c{n}", decision="allow", scope="session")
                for n in range(half)
            ],
        ],
        "new references with every result": [
            *opening,
            *[
                event
                for n in range(half)
                for event in (
                    ToolRequested(
                        call=ToolCall(call_id=f"h{n}", name="list_files", args={}),
                        origin="harness",
                    ),
                    ToolCompleted(
                        call_id=f"h{n}",
                        ok=True,
                        refs=(Ref(kind="file", value=f"f{n}"), Ref(kind=f"kind{n}", value="v")),
                    ),
                )
            ],
        ],
        "an elision per note": [
            *opening,
            *[GuardIntervened(kind="repair_limit", note="a note") for _ in range(half)],
            *[
                ContextCompacted(
                    strategy="elide", elided_call_ids=("c1",), tokens_before=2, tokens_after=1
                )
                for _ in range(half)
            ],
        ],
        "a summary per message": [
            *[UserMessage(message_id=f"q{n}", text="hi") for n in range(size // 3)],
            RunStarted(run_id="run_1"),
            *[MessageDelivered(message_id=f"q{n}") for n in range(size // 3)],
            *summaries,
        ],
        "check results": [
            *opening,
            *[CheckCompleted(name=f"k{n}", ok=True) for n in range(size)],
        ],
    }
    return {
        name: log(SessionCreated(config=SessionConfig()), *datas) for name, datas in shapes.items()
    }


def _cpu_seconds(events: list[Event]) -> float:
    """The least processor time a fold of these events took in a few tries. Processor time
    and the least of several: what the rest of the machine is doing stays out of it."""
    best = float("inf")
    for _ in range(4):
        started = time.process_time()
        fold(events)
        best = min(best, time.process_time() - started)
    return best


def test_a_log_64_times_as_long_takes_nowhere_near_64_squared_times_as_long_to_fold() -> None:
    """Each shape used to: 20,000 messages took seconds to fold, on the event loop, and anyone
    can import such a log. A fold that copies what it has built takes 4,096 times as long for
    64 times the events. A linear one takes 64 times as long, and several times more on a
    machine whose memory is busy, because a long log no longer fits its caches: up to 250
    times was measured on a loaded 16-processor server, and 1,600 or more for the fold as it
    was. The bound sits between the two."""
    short, long = _long_logs(250), _long_logs(16_000)
    slow = {
        name: round(_cpu_seconds(long[name]) / max(_cpu_seconds(short[name]), 1e-4), 1)
        for name in short
    }
    assert {name: ratio for name, ratio in slow.items() if ratio > 1_000} == {}

"""The decision: given the state a log folds to, the one thing to do next.

`decide` is pure. It never performs anything and never invents an id, so the same state always
gives the same effect, which is what replay and crash recovery rely on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence, Set
from dataclasses import dataclass
from datetime import datetime

from singletree.config import EndpointConfig
from singletree.engine import guards, permissions
from singletree.events import (
    ApprovalRequested,
    Budgets,
    Check,
    CheckCompleted,
    Delegable,
    ErrorInfo,
    EventData,
    GuardIntervened,
    MessageDelivered,
    ModelFailed,
    ProposedCall,
    RunCompleted,
    RunStatus,
    ToolCall,
    ToolCompleted,
    ToolStarted,
)
from singletree.protocols import DELEGATE_TOOL, ToolSpec
from singletree.state import (
    Answer,
    Delegation,
    Faults,
    OpenRun,
    PendingCall,
    SessionState,
    approval,
    conversation,
    describe,
)

BRIEF_TOOL = "list_files"

# How long to wait before the next model call after one, two, ... faults in a row.
_BACKOFF_S = (0.5, 1.0, 2.0, 4.0, 8.0, 10.0)
_MODEL_RETRIES = 3  # made however short the endpoint's retry window is
_TIMEOUT_RETRIES = 1  # the same after a call that ran out of time: each may take minutes
_TOOL_ATTEMPTS = 3  # a call that was running at this many crashes is not tried again
_CHECK_OUTPUT_CHARS = 2000  # how much of a failing check's output the model is shown

_INTERRUPTED_TOOL = ErrorInfo(
    kind="interrupted",
    message=(
        "The harness restarted while this ran. Its effect is unknown; inspect the workspace "
        "before retrying."
    ),
)
_INTERRUPTED_MODEL = ErrorInfo(
    kind="interrupted", message="The model call was stopped before it finished.", retryable=True
)
_NO_NESTING = ErrorInfo(
    kind="no_nesting",
    message="A sub-agent cannot delegate. Do the task yourself with the other tools.",
)
_NO_TASK = ErrorInfo(
    kind="invalid_arguments",
    message="Give the sub-agent a task: say what to do and which files.",
)
_STOPPED_FOR_MESSAGE = ErrorInfo(
    kind="interrupted", message="The sub-agent was stopped because the user sent a message."
)
_SUB_AGENT_STALLED = ErrorInfo(
    kind="stalled",
    message="The sub-agent stalled: it kept repeating itself and gave no answer.",
)
_FILES_CHANGED = " Files it changed stay changed."


@dataclass(frozen=True, slots=True)
class Idle:
    """Nothing to do until new input arrives."""


@dataclass(frozen=True, slots=True)
class Wait:
    """A person has to approve or deny a tool call first."""


@dataclass(frozen=True, slots=True)
class Append:
    """Record these events. Nothing outside the log has to happen."""

    events: tuple[EventData, ...]


@dataclass(frozen=True, slots=True)
class StartRun:
    """Open a run and deliver these queued messages to it."""

    message_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Brief:
    """Ask for the workspace listing as a harness call, before the first model call."""


@dataclass(frozen=True, slots=True)
class RunTool:
    call: ToolCall
    attempt: int


@dataclass(frozen=True, slots=True)
class RunCheck:
    check: Check


@dataclass(frozen=True, slots=True)
class ProbeFiles:
    """Look in the workspace for these files the user's messages named."""

    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Return:
    """Close the open `delegate` call with what its sub-agent answered."""

    call: ToolCall
    answer: str


@dataclass(frozen=True, slots=True)
class CallModel:
    backoff_s: float = 0.0  # wait this long first: the previous call failed
    fallback: str | None = None  # call this endpoint and stay with it: the run's own is away


Effect = (
    Idle | Wait | Append | StartRun | Brief | RunTool | RunCheck | ProbeFiles | Return | CallModel
)


def decide(
    state: SessionState,
    *,
    now: datetime,
    specs: Mapping[str, ToolSpec],
    endpoint: EndpointConfig | None = None,
    writers: Set[str] = frozenset(),
) -> Effect:
    """The next effect. `specs` are the tools this session may use, by name, and `writers` the
    names among them of those that can change the workspace. `endpoint` is the one the run's
    model calls go to, whose settings say how long its faults are put up with; None when it is
    not configured (any more).

    While a delegation is open the sub-agent has the next move, and `specs` and `endpoint` are
    its as well."""
    run = state.run
    if run is None:
        if state.queued:
            return StartRun(tuple(message.message_id for message in state.queued))
        return Idle()
    if state.cancel_requested:
        return Append(_end(run, now, "cancelled"))
    if run.sub is not None:
        return _delegated(state, run.sub, now, specs, endpoint, writers)
    return _next(state, run, now, specs, endpoint)


def _next(
    state: SessionState,
    run: OpenRun,
    now: datetime,
    specs: Mapping[str, ToolSpec],
    endpoint: EndpointConfig | None,
) -> Effect:
    """What one conversation does next: the session's own, or a sub-agent's."""
    if run.forced_answer == "missed":
        # Asked for its answer with no tools on offer, the model gave none. Whatever calls it
        # wrote instead are closed, not run: it was already going in circles.
        return Append(_end(run, now, "stalled", error=guards.NO_FINAL_ANSWER))
    answered = not run.calls and run.answer is not None and run.answer.usable
    if not answered:
        # An answer given on the last allowed step is still an answer, so the budget only
        # ends runs that would need more work.
        used_up = _used_up(run, state.config.budgets, now)
        if used_up is not None:
            return Append(_end(run, now, "budget_exhausted", error=used_up))
    if run.calls:
        return _next_call(state, run, specs)
    if run.answer is not None:
        return _conclude(state, run, run.answer, now)
    return _toward_model(state, run, now, specs, endpoint)


def _delegated(
    state: SessionState,
    sub: Delegation,
    now: datetime,
    specs: Mapping[str, ToolSpec],
    endpoint: EndpointConfig | None,
    writers: Set[str],
) -> Effect:
    """A delegation is open: the sub-agent's conversation goes on by the rules of any other,
    within the run's budgets and its own cap on steps. What would end a run there ends the
    delegation here."""
    run = state.run
    assert run is not None
    view = conversation(state)
    own = view.run
    assert own is not None
    answered = not own.calls and own.answer is not None and own.answer.usable
    if not answered:
        used_up = _used_up(run, state.config.budgets, now)
        if used_up is not None:
            return Append(_end(run, now, "budget_exhausted", error=used_up))
        cap = state.config.budgets.max_subagent_steps
        if own.steps >= cap:
            capped = ErrorInfo(
                kind="step_cap",
                message=f"The sub-agent used all {cap} of its steps without giving an answer.",
            )
            return _give_up(run, sub, now, writers, capped)
    effect = _next(view, own, now, specs, endpoint)
    match effect:
        case Append(events) if isinstance(ended := events[-1], RunCompleted):
            if ended.status == "completed":
                return Return(run.calls[0].call, ended.final_text)
            assert ended.error is not None  # a run that does not complete says why
            failed = _SUB_AGENT_STALLED
            if ended.status != "stalled":
                message = f"The sub-agent failed: {ended.error.message}"
                failed = ErrorInfo(kind=ended.error.kind, message=message)
            return _give_up(run, sub, now, writers, failed)
        case Append(events):
            return Append(_tagged(events, sub.call_id))
        case CallModel() if any(message.delivery == "interrupt" for message in state.queued):
            # An interrupt acts where it always does, in place of a model call. The message is
            # the agent's and not the sub-agent's, which has none of the conversation it is in.
            return _give_up(run, sub, now, writers, _STOPPED_FOR_MESSAGE)
        case _:
            return effect


def _give_up(
    run: OpenRun,
    sub: Delegation,
    now: datetime,
    writers: Set[str],
    error: ErrorInfo,
) -> Append:
    """Close what the sub-agent left open, then the delegation as a failed call. The sentence
    says so when the sub-agent may have changed files: the agent cannot know that otherwise."""
    closing = _tagged(_still_open(sub.run, error), sub.call_id)
    if writers & sub.tools_started:
        error = error.model_copy(update={"message": error.message + _FILES_CHANGED})
    failed = ToolCompleted(
        call_id=sub.call_id,
        ok=False,
        error=error,
        duration_ms=(now - sub.started_at).total_seconds() * 1000,
    )
    return Append((*closing, failed))


def _tagged(events: Sequence[EventData], delegation: str) -> tuple[EventData, ...]:
    return tuple(
        event.model_copy(update={"delegation": delegation})
        if isinstance(event, Delegable)
        else event
        for event in events
    )


def notes_due(state: SessionState) -> bool:
    """Whether a session with memory on is still to be shown the notes of earlier sessions: it
    has not been, and no model has answered it yet. The driver records them before it goes
    toward the model, so before the workspace listing where one is made. Where there is no note
    then, nothing is recorded. A sub-agent is never shown them: its conversation starts with
    what `_opening` names, and these open the session alone."""
    if state.run is not None and state.run.sub is not None:
        return False
    return state.config.features.memory and not state.notes_shown and state.answered_by is None


def _next_call(state: SessionState, run: OpenRun, specs: Mapping[str, ToolSpec]) -> Effect:
    """Pending calls are handled one at a time, in the order the model proposed them."""
    undecided = [pending for pending in run.calls if pending.decision is None]
    if undecided:
        # Only a log cut between `model.completed` and its `tool.requested` events gets here.
        return Append(
            tuple(
                permissions.request(
                    ProposedCall(call=p.call, repairs=p.repairs, invalid=p.invalid),
                    p.model_call_id,
                    mode=state.config.permission_mode,
                    grants=state.grants,
                    specs=specs,
                )
                for p in undecided
            )
        )
    head = run.calls[0]
    if head.invalid is not None:
        return Append((_failed(head, head.invalid),))
    if head.decision == "deny":
        return Append((_failed(head, permissions.refusal(head)),))
    if head.decision == "ask":
        standing = approval(head, state.grants)
        if standing == "open":
            unasked = tuple(
                ApprovalRequested(call_id=p.call.call_id, summary=describe(p.call))
                for p in run.calls
                if p.decision == "ask"
                and not p.approval_requested
                and approval(p, state.grants) == "open"
            )
            return Append(unasked) if unasked else Wait()
        if standing == "deny":
            return Append((_failed(head, permissions.refusal(head)),))
    spec = specs.get(head.call.name)
    if spec is None:
        gone = ErrorInfo(kind="unknown_tool", message=f"There is no tool named {head.call.name}.")
        return Append((_failed(head, gone),))
    if head.call.name == DELEGATE_TOOL:
        return _delegate(run, head)
    if head.attempt == 0:
        return RunTool(head.call, attempt=1)
    # The call was started and has no result: the harness crashed while it ran.
    if spec.idempotent and head.attempt < _TOOL_ATTEMPTS:
        return RunTool(head.call, attempt=head.attempt + 1)
    return Append((_failed(head, _INTERRUPTED_TOOL),))


def _delegate(run: OpenRun, head: PendingCall) -> Effect:
    """Start a sub-agent: from its `tool.started` on, the log holds its conversation. A crash
    leaves that open, so it goes on where it stood and is never started a second time."""
    if run.nested:
        return Append((_failed(head, _NO_NESTING),))
    task = head.call.args.get("task")
    if not (isinstance(task, str) and task.strip()):
        return Append((_failed(head, _NO_TASK),))
    return Append((ToolStarted(call_id=head.call.call_id),))


def _conclude(state: SessionState, run: OpenRun, answer: Answer, now: datetime) -> Effect:
    """The last model step asked for nothing: accept it as the answer, or send the model back."""
    if not answer.usable:
        return _act_on(guards.empty_output(run, answer.error), run, now, "failed")
    missing = _missing_files(state, run, now)
    if missing is not None:
        return missing
    if not (run.checks and state.config.features.verify_completion):
        return Append(_end(run, now, "completed"))
    if len(run.check_results) < len(run.checks):
        return RunCheck(run.checks[len(run.check_results)])
    failed = [result for result in run.check_results if not result.ok]
    if not failed:
        return Append(_end(run, now, "completed", verified=True))
    if run.check_rounds < state.config.budgets.max_check_rounds:
        return Append((_check_note(failed, run.checks, run.check_rounds + 1),))
    return Append(_end(run, now, "completed", verified=False))


def _missing_files(state: SessionState, run: OpenRun, now: datetime) -> Effect | None:
    """Look for the files the user's messages named, once in a run, and send the model back to
    work once when one is missing. None when there is nothing (more) to do. A file the
    references hold was seen to exist: if it is gone, the run itself moved or removed it. A
    sub-agent's run names none: its task is not a user's message."""
    if not (state.config.features.named_files and run.named) or run.files_noted:
        return None
    if _used_up(run, state.config.budgets, now) is not None:
        return None  # there is no step left to make the file in
    if run.probed is None:
        known = {*state.refs.get("file", ()), *state.refs.get("dir", ())}
        unknown = tuple(name for name in run.named if name not in known)
        return ProbeFiles(unknown) if unknown else None
    if not run.probed.missing:
        return None
    return Append((guards.missing_files(run.probed),))


def _toward_model(
    state: SessionState,
    run: OpenRun,
    now: datetime,
    specs: Mapping[str, ToolSpec],
    endpoint: EndpointConfig | None,
) -> Effect:
    """Everything that has to be settled before the next model call, then the call."""
    features = state.config.features
    if run.model_call is not None:
        # Requested with no result: a crash, or an interrupt that cancelled the call.
        return Append((ModelFailed(call_id=run.model_call.call_id, error=_INTERRUPTED_MODEL),))
    opening = _opening(state, run, specs)
    if opening is not None:
        return opening
    early = tuple(
        MessageDelivered(message_id=message.message_id)
        for message in state.queued
        if message.delivery != "after_turn"
    )
    if early:
        return Append(early)
    invalid = guards.invalid_calls(run)
    if invalid is not None:
        return _act_on(invalid, run, now, "failed")
    stalled = None
    if features.stall_guard:
        stalled = guards.stall(run, features, _usable(state, run, specs))
    if stalled is not None:
        return _act_on(stalled, run, now, "stalled")
    if run.faults is not None:
        return _after_faults(state, run, run.faults, now, endpoint)
    return CallModel()


def _usable(state: SessionState, run: OpenRun, specs: Mapping[str, ToolSpec]) -> list[str]:
    """The tools the model is offered in this conversation and may call, in the order it is
    shown them: not those the session's permissions always deny, nor `delegate` in a
    sub-agent's conversation."""
    readonly = state.config.permission_mode == "readonly"
    return [
        name
        for name, spec in specs.items()
        if not (readonly and spec.mutating) and not (run.nested and name == DELEGATE_TOOL)
    ]


def _opening(
    state: SessionState, run: OpenRun, specs: Mapping[str, ToolSpec]
) -> Append | Brief | None:
    """What a conversation is given before its first model call, one thing at a time; None
    when it has all of it. What opens a session does not open a sub-agent's conversation, so
    each has its own list."""
    brief = state.config.features.env_brief and not state.briefed and BRIEF_TOOL in specs
    if run.nested:
        # Its task, which the fold gave it, and the workspace listing: it starts with none of
        # the agent's conversation, and the files may have changed since the agent's listing.
        return Brief() if brief else None
    if run.messages == 0 and state.queued:
        # Only a log cut inside the append that opened the run gets here: the run has nothing
        # to work on until the messages it was opened for are delivered.
        return Append(tuple(MessageDelivered(message_id=m.message_id) for m in state.queued))
    if brief and state.runs == 1 and run.steps == 0:
        return Brief()
    return None


def _after_faults(
    state: SessionState,
    run: OpenRun,
    faults: Faults,
    now: datetime,
    endpoint: EndpointConfig | None,
) -> Effect:
    """Call the model again after a pause, until its faults have lasted for the endpoint's
    retry window or the pause would outlast the run's time budget. Then turn to the endpoint's
    fallback, or end the run.

    A server that hangs is the slow case: every call to it lasts until its time is up, and a
    few of them are the whole budget."""
    if not faults.error.retryable:
        return Append(_end(run, now, "failed", error=faults.error))
    window_s = 0.0 if endpoint is None else endpoint.retry_window_s
    fallback = None if endpoint is None else endpoint.fallback
    # The pause counts from the fault: input that came meanwhile does not start it again.
    pause_s = _BACKOFF_S[min(faults.count, len(_BACKOFF_S)) - 1]
    pause_s -= (now - faults.latest).total_seconds()
    # And the window counts up to the last fault, not to now: a worker that takes over a run
    # after a while has not asked the server yet.
    lasted_s = (faults.latest - faults.since).total_seconds()
    left_s = state.config.budgets.max_seconds - _spent_s(run, now)
    timed_out = faults.error.kind == "timeout"
    retries = _TIMEOUT_RETRIES if timed_out else _MODEL_RETRIES
    given_up = pause_s >= left_s or (faults.count > retries and lasted_s >= window_s)
    if endpoint is not None and fallback is not None and timed_out:
        # The next call may take as long again. The fallback is to have at least that much time
        # for the work.
        given_up = given_up or left_s <= 2 * endpoint.first_token_limit_s
    if fallback is not None and run.endpoint == state.config.model:
        # A run starts at the session's own endpoint. When the last answer came from a
        # fallback, one fault is enough to know that nothing has changed.
        given_up = given_up or state.answered_by not in (None, run.endpoint)
    if not given_up:
        return CallModel(backoff_s=max(pause_s, 0.0))
    if fallback is not None:
        return CallModel(fallback=fallback)
    return Append(_end(run, now, "failed", error=faults.error))


def _act_on(
    verdict: GuardIntervened | ErrorInfo, run: OpenRun, now: datetime, status: RunStatus
) -> Effect:
    if isinstance(verdict, GuardIntervened):
        return Append((verdict,))
    return Append(_end(run, now, status, error=verdict))


def _end(
    run: OpenRun,
    now: datetime,
    status: RunStatus,
    *,
    error: ErrorInfo | None = None,
    verified: bool | None = None,
) -> tuple[EventData, ...]:
    """The events that close a run. Whatever is still open is closed first, so every
    `model.requested` and every proposed call in the log has an outcome."""
    reason = error or ErrorInfo(kind=status, message=f"The run ended first ({status}).")
    closing: list[EventData] = []
    if run.sub is not None:
        closing.extend(_tagged(_still_open(run.sub.run, reason), run.sub.call_id))
    closing.extend(_still_open(run, reason))
    answer = run.answer
    completed = RunCompleted(
        run_id=run.run_id,
        status=status,
        final_text=answer.text if answer is not None and answer.usable else "",
        verified=verified,
        steps=run.steps + run.delegated_steps,
        usage=run.usage,
        duration_ms=(now - run.started_at).total_seconds() * 1000,
        error=error,
    )
    return (*closing, completed)


def _still_open(run: OpenRun, reason: ErrorInfo) -> list[EventData]:
    """The events that close what a conversation has open: its model call and its calls."""
    closing: list[EventData] = []
    if run.model_call is not None:
        closing.append(ModelFailed(call_id=run.model_call.call_id, error=reason))
    closing.extend(_failed(pending, reason) for pending in run.calls)
    return closing


def _used_up(run: OpenRun, budgets: Budgets, now: datetime) -> ErrorInfo | None:
    if run.steps + run.delegated_steps >= budgets.max_steps:
        return ErrorInfo(kind="max_steps", message=f"The run used all {budgets.max_steps} steps.")
    tokens = run.usage.prompt_tokens + run.usage.completion_tokens
    if tokens >= budgets.max_tokens:
        return ErrorInfo(
            kind="max_tokens", message=f"The run used {tokens} of {budgets.max_tokens} tokens."
        )
    if _spent_s(run, now) >= budgets.max_seconds:
        return ErrorInfo(
            kind="max_seconds", message=f"The run used all {budgets.max_seconds} seconds."
        )
    return None


def _spent_s(run: OpenRun, now: datetime) -> float:
    """How much of its time budget the run has used: waiting for an approval does not count."""
    return (now - run.started_at).total_seconds() - run.waited_s


def _failed(pending: PendingCall, error: ErrorInfo) -> ToolCompleted:
    return ToolCompleted(call_id=pending.call.call_id, ok=False, error=error)


def _check_note(
    failed: list[CheckCompleted], checks: Sequence[Check], round_number: int
) -> GuardIntervened:
    """Tell the model which checks failed. The command is quoted because many checks print
    nothing when they fail (`test a = b`), and then it is all the model has to go on."""
    commands = {check.name: check.command for check in checks}
    reports = []
    for result in failed:
        code = "no exit code" if result.exit_code is None else f"exit code {result.exit_code}"
        output = result.output[-_CHECK_OUTPUT_CHARS:].strip() or "(the command printed nothing)"
        reports.append(
            f"{result.name}: `{commands.get(result.name, result.name)}` ({code})\n{output}"
        )
    return GuardIntervened(
        kind="check_failed",
        note=(
            "The work is not finished: these completion checks failed.\n\n"
            + "\n\n".join(reports)
            + "\n\nFix what they report, then give your final answer again."
        ),
        detail={"round": round_number, "failed": [result.name for result in failed]},
    )

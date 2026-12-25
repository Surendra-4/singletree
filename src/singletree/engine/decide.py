"""The decision: given the state a log folds to, the one thing to do next.

`decide` is pure. It never performs anything and never invents an id, so the same state always
gives the same effect, which is what replay and crash recovery rely on.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from singletree.engine import guards, permissions
from singletree.events import (
    ApprovalRequested,
    Budgets,
    Check,
    CheckCompleted,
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
)
from singletree.protocols import ToolSpec
from singletree.state import Answer, OpenRun, PendingCall, SessionState, approval, describe

BRIEF_TOOL = "list_files"

_MODEL_RETRIES = 3
_BACKOFF_BASE_S = 0.5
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
class CallModel:
    backoff_s: float = 0.0  # wait this long first: the previous call failed


Effect = Idle | Wait | Append | StartRun | Brief | RunTool | RunCheck | CallModel


def decide(state: SessionState, *, now: datetime, specs: Mapping[str, ToolSpec]) -> Effect:
    """The next effect. `specs` are the tools this session may use, by name."""
    run = state.run
    if run is None:
        if state.queued:
            return StartRun(tuple(message.message_id for message in state.queued))
        return Idle()
    if state.cancel_requested:
        return Append(_end(run, now, "cancelled"))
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
    return _toward_model(state, run, now, specs)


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
    if head.attempt == 0:
        return RunTool(head.call, attempt=1)
    # The call was started and has no result: the harness crashed while it ran.
    if spec.idempotent and head.attempt < _TOOL_ATTEMPTS:
        return RunTool(head.call, attempt=head.attempt + 1)
    return Append((_failed(head, _INTERRUPTED_TOOL),))


def _conclude(state: SessionState, run: OpenRun, answer: Answer, now: datetime) -> Effect:
    """The last model step asked for nothing: accept it as the answer, or send the model back."""
    if not answer.usable:
        return _act_on(guards.empty_output(run, answer.error), run, now, "failed")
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


def _toward_model(
    state: SessionState, run: OpenRun, now: datetime, specs: Mapping[str, ToolSpec]
) -> Effect:
    """Everything that has to be settled before the next model call, then the call."""
    features = state.config.features
    if run.model_call is not None:
        # Requested with no result: a crash, or an interrupt that cancelled the call.
        return Append((ModelFailed(call_id=run.model_call.call_id, error=_INTERRUPTED_MODEL),))
    if run.messages == 0 and state.queued:
        # Only a log cut inside the append that opened the run gets here: the run has nothing
        # to work on until the messages it was opened for are delivered.
        return Append(tuple(MessageDelivered(message_id=m.message_id) for m in state.queued))
    if (
        features.env_brief
        and not state.briefed
        and state.runs == 1
        and run.steps == 0
        and BRIEF_TOOL in specs
    ):
        return Brief()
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
        stalled = guards.stall(run, final_on_stall=features.final_on_stall)
    if stalled is not None:
        return _act_on(stalled, run, now, "stalled")
    fault = run.last_fault
    if fault is None:
        return CallModel()
    if not fault.retryable or run.fault_streak > _MODEL_RETRIES:
        return Append(_end(run, now, "failed", error=fault))
    return CallModel(backoff_s=_BACKOFF_BASE_S * 2 ** (run.fault_streak - 1))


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
    if run.model_call is not None:
        closing.append(ModelFailed(call_id=run.model_call.call_id, error=reason))
    closing.extend(_failed(pending, reason) for pending in run.calls)
    answer = run.answer
    completed = RunCompleted(
        run_id=run.run_id,
        status=status,
        final_text=answer.text if answer is not None and answer.usable else "",
        verified=verified,
        steps=run.steps,
        usage=run.usage,
        duration_ms=(now - run.started_at).total_seconds() * 1000,
        error=error,
    )
    return (*closing, completed)


def _used_up(run: OpenRun, budgets: Budgets, now: datetime) -> ErrorInfo | None:
    if run.steps >= budgets.max_steps:
        return ErrorInfo(kind="max_steps", message=f"The run used all {budgets.max_steps} steps.")
    tokens = run.usage.prompt_tokens + run.usage.completion_tokens
    if tokens >= budgets.max_tokens:
        return ErrorInfo(
            kind="max_tokens", message=f"The run used {tokens} of {budgets.max_tokens} tokens."
        )
    if (now - run.started_at).total_seconds() - run.waited_s >= budgets.max_seconds:
        return ErrorInfo(
            kind="max_seconds", message=f"The run used all {budgets.max_seconds} seconds."
        )
    return None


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

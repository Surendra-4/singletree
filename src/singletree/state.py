"""What a session log means.

`fold` turns a log into the `SessionState` the engine decides from. It is pure and total, so
every worker that reads the same log holds the same state. That is what makes a session
resumable by any worker from any point.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from pydantic import JsonValue

from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    CancelRequested,
    Check,
    CheckCompleted,
    ContextCompacted,
    Decision,
    ErrorInfo,
    Event,
    GuardIntervened,
    MessageDelivered,
    ModelCompleted,
    ModelFailed,
    ModelRequested,
    Origin,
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
from singletree.protocols import (
    AssistantStep,
    HarnessNote,
    RefTable,
    Summary,
    ToolOutcome,
    TranscriptItem,
    UserTurn,
)

INITIAL_CHARS_PER_TOKEN = 3.5
_MIN_CHARS_PER_TOKEN = 1.0
_MAX_CHARS_PER_TOKEN = 8.0
ACTION_WINDOW = 6  # how many finished tool calls the stall guard can look back on
_DESCRIPTION_CHARS = 160


@dataclass(frozen=True, slots=True)
class Entry:
    """A transcript item and the log position it came from, so compaction can cut by position."""

    seq: int
    item: TranscriptItem


@dataclass(frozen=True, slots=True)
class PendingCall:
    """A tool call that has been asked for and has no `tool.completed` yet."""

    call: ToolCall
    origin: Origin = "model"
    model_call_id: str | None = None
    repairs: tuple[str, ...] = ()
    invalid: ErrorInfo | None = None
    decision: Decision | None = None  # None until `tool.requested`
    rule: str = ""
    approval_requested: bool = False
    resolution: ApprovalResolved | None = None
    attempt: int = 0  # 0 until `tool.started`


@dataclass(frozen=True, slots=True)
class Answer:
    """A model step that proposed no tool calls: the candidate final answer."""

    text: str
    error: ErrorInfo | None = None

    @property
    def usable(self) -> bool:
        return self.error is None and bool(self.text.strip())


@dataclass(frozen=True, slots=True)
class Action:
    """One finished tool call of the model, as the stall guard compares them."""

    description: str
    signature: str  # hash of the tool name, its canonical arguments and the result
    ok: bool


@dataclass(frozen=True, slots=True)
class OpenRun:
    run_id: str
    started_at: datetime
    messages: int = 0  # user messages delivered to this run
    steps: int = 0  # model steps that completed
    usage: Usage = field(default_factory=Usage)
    checks: tuple[Check, ...] = ()
    check_results: tuple[CheckCompleted, ...] = ()  # the round in progress
    check_rounds: int = 0  # failed rounds that sent the model back to work
    waited_s: float = 0.0  # spent blocked on a person's approval: not the run's time
    calls: tuple[PendingCall, ...] = ()  # in the order the model proposed them
    model_call: ModelRequested | None = None  # requested, with no result in the log yet
    answer: Answer | None = None  # set while the last model step proposed no calls
    empty_streak: int = 0  # consecutive steps with no calls and no usable text
    invalid_streak: int = 0  # consecutive steps whose calls were all invalid
    repair_noted: bool = False  # the model was already told about the current invalid streak
    fault_streak: int = 0  # consecutive failed model calls
    last_fault: ErrorInfo | None = None
    actions: tuple[Action, ...] = ()  # the last ACTION_WINDOW finished calls since a stall note
    stall_triggers: int = 0
    # The stall guard asked for the final answer: "due" while the next model step must give it
    # and is offered no tools, "missed" once that step came back as anything else.
    forced_answer: Literal["due", "missed"] | None = None


@dataclass(frozen=True, slots=True)
class SessionState:
    seq: int = 0  # the last log position folded in
    config: SessionConfig = field(default_factory=SessionConfig)
    entries: tuple[Entry, ...] = ()
    queued: tuple[UserMessage, ...] = ()  # user messages the model has not been shown yet
    run: OpenRun | None = None
    runs: int = 0  # runs started so far
    refs: RefTable = field(default_factory=dict)
    grants: frozenset[str] = frozenset()  # tools approved for the rest of the session
    cancel_requested: bool = False
    last_snapshot_id: str | None = None
    last_ts: datetime | None = None  # when the last event was stored
    chars_per_token: float = INITIAL_CHARS_PER_TOKEN
    briefed: bool = False  # the harness has listed the workspace for the model

    @property
    def transcript(self) -> tuple[TranscriptItem, ...]:
        return tuple(entry.item for entry in self.entries)


def fold(events: Iterable[Event]) -> SessionState:
    """The state a log describes. `fold(a + b)` equals applying `b` to `fold(a)` one by one."""
    state = SessionState()
    for event in events:
        state = apply(state, event)
    return state


def apply(state: SessionState, event: Event) -> SessionState:
    """The state after one more event.

    An event that does not fit the state (a result for a call that is not open, say) changes
    nothing but `seq`, so a log cut at any point, as a fork or a crash leaves it, still folds.
    """
    return replace(_apply(_waited(state, event.ts), event), seq=event.seq, last_ts=event.ts)


def approval(pending: PendingCall, grants: frozenset[str]) -> Literal["allow", "deny", "open"]:
    """Where a call that needs approval stands. A session grant given after the call was
    proposed covers it too, so approving one write "for the session" releases the others."""
    if pending.resolution is not None:
        return pending.resolution.decision
    return "allow" if pending.call.name in grants else "open"


def canonical(args: Mapping[str, JsonValue]) -> str:
    return json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def describe(call: ToolCall) -> str:
    """The call on one short line, for harness notes and approval prompts."""
    text = f"{call.name}({canonical(call.args)})"
    return text if len(text) <= _DESCRIPTION_CHARS else f"{text[:_DESCRIPTION_CHARS]}...)"


def elision_stub(output: str) -> str:
    return f"[output removed to save context: {len(output)} chars. Run the tool again to see it.]"


def elided(entries: Sequence[Entry], call_ids: Iterable[str]) -> tuple[Entry, ...]:
    """The transcript with the outputs of these tool calls replaced by a one-line stub."""
    ids = frozenset(call_ids)
    return tuple(
        Entry(entry.seq, _stubbed(entry.item))
        if isinstance(entry.item, ToolOutcome)
        and entry.item.call_id in ids
        and not entry.item.elided
        else entry
        for entry in entries
    )


def summarized(entries: Sequence[Entry], upto_seq: int, text: str) -> tuple[Entry, ...]:
    """The transcript with everything up to `upto_seq` replaced by a summary, except what the
    user said: constraints the user stated survive compaction."""
    cut = next((i for i, entry in enumerate(entries) if entry.seq > upto_seq), len(entries))
    kept = tuple(entry for entry in entries[:cut] if isinstance(entry.item, UserTurn))
    return (*kept, Entry(upto_seq, Summary(text=text)), *entries[cut:])


def _stubbed(outcome: ToolOutcome) -> ToolOutcome:
    return ToolOutcome(
        call_id=outcome.call_id,
        name=outcome.name,
        ok=outcome.ok,
        output=elision_stub(outcome.output),
        elided=True,
    )


def _waited(state: SessionState, now: datetime) -> SessionState:
    """Count the time since the last event as waiting when the run was blocked on a person:
    someone who takes an hour to approve a call has not used up the run's time budget."""
    run = state.run
    if run is None or state.last_ts is None or not run.calls:
        return state
    head = run.calls[0]
    blocked = (
        head.decision == "ask"
        and head.approval_requested
        and approval(head, state.grants) == "open"
    )
    if not blocked:
        return state
    gap = max((now - state.last_ts).total_seconds(), 0.0)
    return replace(state, run=replace(run, waited_s=run.waited_s + gap))


_RunEvent = (
    ModelRequested
    | ModelCompleted
    | ModelFailed
    | ToolRequested
    | ApprovalRequested
    | ApprovalResolved
    | ToolStarted
    | ToolCompleted
    | GuardIntervened
    | CheckCompleted
)


def _apply(state: SessionState, event: Event) -> SessionState:
    data = event.data
    match data:
        case SessionCreated():
            return replace(state, config=data.config)
        case UserMessage():
            return replace(state, queued=(*state.queued, data))
        case MessageDelivered():
            return _deliver(state, event.seq, data.message_id)
        case RunStarted():
            run = OpenRun(run_id=data.run_id, started_at=event.ts)
            return replace(state, run=run, runs=state.runs + 1, cancel_requested=False)
        case RunCompleted():
            return replace(state, run=None, cancel_requested=False)
        case CancelRequested():
            # A cancel with no run open has nothing to stop, and must not stop the next run.
            return replace(state, cancel_requested=state.run is not None)
        case WorkspaceSnapshotted():
            return replace(state, last_snapshot_id=data.snapshot_id or state.last_snapshot_id)
        case ContextCompacted():
            return _compact(state, data)
        case _:
            if state.run is None:
                return state
            return _apply_in_run(state, state.run, event.seq, data)


def _apply_in_run(state: SessionState, run: OpenRun, seq: int, data: _RunEvent) -> SessionState:
    match data:
        case ModelRequested():
            return replace(state, run=replace(run, model_call=data))
        case ModelCompleted():
            return _model_completed(state, run, seq, data)
        case ModelFailed():
            return replace(state, run=_model_failed(run, data.error))
        case ToolRequested():
            return _tool_requested(state, run, seq, data)
        case ApprovalRequested():
            asked = _with_call(run, data.call_id, lambda p: replace(p, approval_requested=True))
            return replace(state, run=asked)
        case ApprovalResolved():
            return _approval_resolved(state, run, data)
        case ToolStarted():
            started = _with_call(run, data.call_id, lambda p: replace(p, attempt=data.attempt))
            return replace(state, run=started)
        case ToolCompleted():
            return _tool_completed(state, run, seq, data)
        case GuardIntervened():
            note = Entry(seq, HarnessNote(text=data.note))
            return replace(state, run=_intervened(run, data), entries=(*state.entries, note))
        case CheckCompleted():
            return replace(state, run=replace(run, check_results=(*run.check_results, data)))


def _deliver(state: SessionState, seq: int, message_id: str) -> SessionState:
    message = next((m for m in state.queued if m.message_id == message_id), None)
    if message is None:
        return state
    run = state.run
    if run is not None:
        # A later message can restate a check: one command per name, the newest.
        checks = {check.name: check for check in (*run.checks, *message.checks)}
        run = replace(run, checks=tuple(checks.values()), messages=run.messages + 1)
    turn = Entry(seq, UserTurn(message_id=message.message_id, text=message.text))
    return replace(
        state,
        queued=tuple(m for m in state.queued if m is not message),
        entries=(*state.entries, turn),
        run=run,
    )


def _compact(state: SessionState, data: ContextCompacted) -> SessionState:
    if data.strategy == "elide":
        return replace(state, entries=elided(state.entries, data.elided_call_ids))
    if data.summary is None or data.summarized_upto_seq is None:
        return state
    return replace(state, entries=summarized(state.entries, data.summarized_upto_seq, data.summary))


def _model_completed(
    state: SessionState, run: OpenRun, seq: int, data: ModelCompleted
) -> SessionState:
    chars_per_token = _corrected(state.chars_per_token, run.model_call, data)
    answer = None if data.calls else Answer(text=data.text, error=data.parse_error)
    empty = answer is not None and not answer.usable
    all_invalid = bool(data.calls) and all(c.invalid is not None for c in data.calls)
    forced_answer = run.forced_answer
    if forced_answer == "due":
        forced_answer = None if answer is not None and answer.usable else "missed"
    proposed = tuple(
        PendingCall(call=c.call, model_call_id=data.call_id, repairs=c.repairs, invalid=c.invalid)
        for c in data.calls
    )
    run = replace(
        run,
        steps=run.steps + 1,
        usage=Usage(
            prompt_tokens=run.usage.prompt_tokens + data.usage.prompt_tokens,
            completion_tokens=run.usage.completion_tokens + data.usage.completion_tokens,
            cached_tokens=run.usage.cached_tokens + data.usage.cached_tokens,
        ),
        calls=(*run.calls, *proposed),
        model_call=None,
        answer=answer,
        empty_streak=run.empty_streak + 1 if empty else 0,
        invalid_streak=run.invalid_streak + 1 if all_invalid else 0,
        repair_noted=run.repair_noted and all_invalid,
        fault_streak=0,
        last_fault=None,
        forced_answer=forced_answer,
    )
    entries = state.entries
    if data.calls or data.text.strip():
        step = AssistantStep(
            call_id=data.call_id,
            text=data.text,
            reasoning=data.reasoning,
            calls=tuple(c.call for c in data.calls),
        )
        entries = (*entries, Entry(seq, step))
    return replace(state, run=run, entries=entries, chars_per_token=chars_per_token)


def _corrected(
    chars_per_token: float, request: ModelRequested | None, data: ModelCompleted
) -> float:
    """The ratio that would have made the request's estimate match what the server counted."""
    if request is None or request.call_id != data.call_id:
        return chars_per_token
    if request.est_prompt_tokens <= 0 or data.usage.prompt_tokens <= 0:
        return chars_per_token
    measured = chars_per_token * request.est_prompt_tokens / data.usage.prompt_tokens
    return min(max(measured, _MIN_CHARS_PER_TOKEN), _MAX_CHARS_PER_TOKEN)


def _model_failed(run: OpenRun, error: ErrorInfo) -> OpenRun:
    if error.kind == "interrupted":  # the harness stopped the call; the model did not fail
        return replace(run, model_call=None)
    return replace(run, model_call=None, fault_streak=run.fault_streak + 1, last_fault=error)


def _tool_requested(
    state: SessionState, run: OpenRun, seq: int, data: ToolRequested
) -> SessionState:
    if data.origin == "model":
        decided = _with_call(
            run,
            data.call.call_id,
            lambda p: replace(p, decision=data.decision, rule=data.rule),
        )
        return replace(state, run=decided)
    # A harness call is shown to the model as a step it took, so every tool result in the
    # transcript follows an assistant step that asked for it, whatever the protocol.
    pending = PendingCall(call=data.call, origin="harness", decision=data.decision, rule=data.rule)
    step = AssistantStep(call_id=data.call.call_id, calls=(data.call,))
    return replace(
        state,
        run=replace(run, calls=(*run.calls, pending)),
        entries=(*state.entries, Entry(seq, step)),
        briefed=True,
    )


def _approval_resolved(state: SessionState, run: OpenRun, data: ApprovalResolved) -> SessionState:
    pending = _find(run, data.call_id)
    if pending is None:
        return state
    grants = state.grants
    if data.decision == "allow" and data.scope == "session":
        grants = grants | {pending.call.name}
    resolved = _with_call(run, data.call_id, lambda p: replace(p, resolution=data))
    return replace(state, run=resolved, grants=grants)


def _tool_completed(
    state: SessionState, run: OpenRun, seq: int, data: ToolCompleted
) -> SessionState:
    pending = _find(run, data.call_id)
    if pending is None:
        return state
    output = data.output or (data.error.message if data.error is not None else "")
    actions = run.actions
    if pending.origin == "model" and pending.invalid is None:
        action = Action(
            description=describe(pending.call),
            signature=_signature(pending.call, data.ok, output),
            ok=data.ok,
        )
        actions = (*actions, action)[-ACTION_WINDOW:]
    index = run.calls.index(pending)
    outcome = ToolOutcome(call_id=data.call_id, name=pending.call.name, ok=data.ok, output=output)
    return replace(
        state,
        run=replace(run, calls=(*run.calls[:index], *run.calls[index + 1 :]), actions=actions),
        entries=(*state.entries, Entry(seq, outcome)),
        refs=_merged(state.refs, data.refs),
    )


def _intervened(run: OpenRun, data: GuardIntervened) -> OpenRun:
    match data.kind:
        case "stall":
            # Start counting afresh, so the next trigger needs new evidence after the note.
            # The event itself says whether it took the tools away, so a log recorded with that
            # switched off, or before it existed, folds to the requests it was recorded with.
            forced = "due" if data.detail.get("final_only") is True else run.forced_answer
            return replace(
                run, stall_triggers=run.stall_triggers + 1, actions=(), forced_answer=forced
            )
        case "repair_limit":
            return replace(run, repair_noted=True)
        case "check_failed":
            return replace(run, check_rounds=run.check_rounds + 1, check_results=(), answer=None)
        case "empty_output":
            return replace(run, answer=None)


def _find(run: OpenRun, call_id: str) -> PendingCall | None:
    return next((p for p in run.calls if p.call.call_id == call_id), None)


def _with_call(run: OpenRun, call_id: str, change: Callable[[PendingCall], PendingCall]) -> OpenRun:
    return replace(
        run, calls=tuple(change(p) if p.call.call_id == call_id else p for p in run.calls)
    )


def _signature(call: ToolCall, ok: bool, output: str) -> str:
    result = hashlib.sha256(f"{ok}\n{output}".encode()).hexdigest()
    return hashlib.sha256(f"{call.name}\n{canonical(call.args)}\n{result}".encode()).hexdigest()


def _merged(table: RefTable, refs: Sequence[Ref]) -> RefTable:
    if not refs:
        return table
    merged = dict(table)
    for kind in dict.fromkeys(ref.kind for ref in refs):
        known = merged.get(kind, ())
        seen = set(known)
        fresh = dict.fromkeys(r.value for r in refs if r.kind == kind and r.value not in seen)
        merged[kind] = (*known, *fresh)
    return merged

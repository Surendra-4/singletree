"""What a session log means.

`fold` turns a log into the `SessionState` the engine decides from. It is pure and total, so
every worker that reads the same log holds the same state. That is what makes a session
resumable by any worker from any point.

The state is immutable, and a log can be as long as the server allows. So the fold does not
make a new state per event: it fills the builders at the end of this file in one pass over the
events and freezes them once. Every event costs the same small amount of work, whatever the
log held before it, and that holds for a log nobody wrote in good faith as well.
"""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from pydantic import JsonValue

from singletree import urls
from singletree.actions.render import quoted
from singletree.events import (
    ApprovalRequested,
    ApprovalResolved,
    CancelRequested,
    Check,
    CheckCompleted,
    ContextCompacted,
    Decision,
    Delegable,
    ErrorInfo,
    Event,
    FilesProbed,
    GuardIntervened,
    MemoryShown,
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
    ToolsOffered,
    ToolStarted,
    Usage,
    UserMessage,
    WorkspaceSnapshotted,
)
from singletree.filenames import named_files
from singletree.notes import shown_text
from singletree.protocols import (
    DELEGATE_TOOL,
    AssistantStep,
    HarnessNote,
    RefTable,
    Summary,
    ToolOutcome,
    ToolSpec,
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
    repeated: bool = False  # with features.repeat_guard: the signature came earlier in the run


@dataclass(frozen=True, slots=True)
class Faults:
    """Model calls that failed in a row, all of them to one endpoint."""

    count: int
    since: datetime  # when the first of them had failed
    latest: datetime  # when the last of them had
    error: ErrorInfo  # of the last one


@dataclass(frozen=True, slots=True)
class OpenRun:
    run_id: str
    started_at: datetime
    endpoint: str  # where its last model call went; the session's own before the first
    messages: int = 0  # user messages delivered to this run
    steps: int = 0  # model steps that completed
    usage: Usage = field(default_factory=Usage)
    checks: tuple[Check, ...] = ()
    check_results: tuple[CheckCompleted, ...] = ()  # the round in progress
    check_rounds: int = 0  # failed rounds that sent the model back to work
    named: tuple[str, ...] = ()  # files the user's messages in this run name
    probed: FilesProbed | None = None  # what the workspace held of them, once looked at
    files_noted: bool = False  # the model was told that some of them are missing
    waited_s: float = 0.0  # spent blocked on a person's approval: not the run's time
    calls: tuple[PendingCall, ...] = ()  # in the order the model proposed them
    model_call: ModelRequested | None = None  # requested, with no result in the log yet
    answer: Answer | None = None  # set while the last model step proposed no calls
    empty_streak: int = 0  # consecutive steps with no calls and no usable text
    invalid_streak: int = 0  # consecutive steps whose calls were all invalid
    repair_noted: bool = False  # the model was already told about the current invalid streak
    faults: Faults | None = None  # None once a model call has completed
    actions: tuple[Action, ...] = ()  # the last ACTION_WINDOW finished calls since a stall note
    # With features.repeat_guard: the signatures of every finished call of the model in the run
    # since a user message was last delivered into it, which `Action.repeated` is told by.
    seen: frozenset[str] = frozenset()
    called: frozenset[str] = frozenset()  # the tools the model proposed calls to in this run
    stall_triggers: int = 0
    # The stall guard asked for the final answer: "due" while the next model step must give it
    # and is offered no tools, "missed" once that step came back as anything else.
    forced_answer: Literal["due", "missed"] | None = None
    nested: bool = False  # this is a sub-agent's conversation, which cannot delegate
    delegated_steps: int = 0  # model steps of its sub-agents; their tokens are in `usage`
    sub: Delegation | None = None  # set while a `delegate` call is being carried out


@dataclass(frozen=True, slots=True)
class Delegation:
    """A `delegate` call that is open: the sub-agent's conversation, kept like the run's own."""

    call_id: str
    started_at: datetime
    entries: tuple[Entry, ...]  # its transcript, which starts with the task
    run: OpenRun  # its calls, model call, answer and guards
    briefed: bool = False  # the harness has listed the workspace for it
    tools_started: frozenset[str] = frozenset()  # names, to say whether files may have changed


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
    notes_shown: bool = False  # the model has been shown the notes of earlier sessions
    answered_by: str | None = None  # the endpoint of the last model call that completed
    offered: ToolsOffered | None = None  # tools beyond the built-in ones, as last recorded

    @property
    def transcript(self) -> tuple[TranscriptItem, ...]:
        return tuple(entry.item for entry in self.entries)


def fold(events: Iterable[Event]) -> SessionState:
    """The state a log describes. `fold(a + b)` equals `advance(fold(a), b)`."""
    return advance(SessionState(), events)


def advance(state: SessionState, events: Iterable[Event]) -> SessionState:
    """The state after more events, in one pass over them.

    An event that does not fit the state (a result for a call that is not open, say) changes
    nothing but `seq`, so a log cut at any point, as a fork or a crash leaves it, still folds.
    """
    building = _Fold(state)
    for event in events:
        _waited(building, event.ts)
        _apply(building, event)
        building.seq, building.last_ts = event.seq, event.ts
    return building.freeze()


def apply(state: SessionState, event: Event) -> SessionState:
    """The state after one more event. For many events use `advance`: this builds a whole
    state each time it is called."""
    return advance(state, (event,))


def conversation(state: SessionState) -> SessionState:
    """The conversation that has the next move, seen as a session: the sub-agent's while a
    delegation is open, else the session's own. The rules that drive one drive the other."""
    run = state.run
    if run is None or run.sub is None:
        return state
    sub = run.sub
    return replace(
        state,
        entries=sub.entries,
        run=replace(sub.run, started_at=run.started_at, waited_s=run.waited_s),
        queued=(),
        briefed=sub.briefed,
    )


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


def offered_specs(offered: ToolsOffered | None) -> list[ToolSpec]:
    """The recorded specs as the model is shown them. The keys of their schemas are sorted: a
    store may give them back in another order, and the prompt has to come out the same."""
    if offered is None:
        return []
    return [
        spec.model_copy(update={"parameters": json.loads(canonical(spec.parameters))})
        for spec in offered.tools
    ]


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


# ---------------------------------------------------------------------------- what an event means


def _waited(state: _Fold, now: datetime) -> None:
    """Count the time since the last event as waiting when the run was blocked on a person:
    someone who takes an hour to approve a call has not used up the run's time budget."""
    run = state.run
    if run is None or state.last_ts is None:
        return
    tool = (run if run.sub is None else run.sub.run).calls.awaited()
    if tool is not None and not state.granted(tool):
        run.waited_s += max((now - state.last_ts).total_seconds(), 0.0)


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
    | FilesProbed
    | CheckCompleted
)


def _apply(state: _Fold, event: Event) -> None:
    data = event.data
    match data:
        case SessionCreated():
            state.config = data.config
        case UserMessage():
            state.queued.add(data)
        case MessageDelivered():
            _deliver(state, event.seq, data.message_id)
        case ToolsOffered():
            state.offered = data
        case RunStarted():
            state.run = _Run(
                OpenRun(run_id=data.run_id, started_at=event.ts, endpoint=state.config.model)
            )
            state.runs += 1
            state.cancel_requested = False
        case RunCompleted():
            state.run = None
            state.cancel_requested = False
        case CancelRequested():
            # A cancel with no run open has nothing to stop, and must not stop the next run.
            state.cancel_requested = state.run is not None
        case WorkspaceSnapshotted():
            state.last_snapshot_id = data.snapshot_id or state.last_snapshot_id
            state.refs.add(data.refs)
        case ContextCompacted():
            compacted = _talk(state, data.delegation)
            if compacted is not None:
                _compact(compacted, data)
        case MemoryShown():
            state.entries.add(Entry(event.seq, HarnessNote(text=shown_text(data.notes))))
            state.refs.add(tuple(Ref(kind="note", value=note.id) for note in data.notes))
            state.notes_shown = True
        case _:
            if state.run is not None:
                _apply_in_run(state, state.run, event, data)


def _talk(state: _Fold, delegation: str | None) -> _Fold | _Sub | None:
    """The conversation an event is of: the session's own, the open delegation's, or none."""
    if delegation is None:
        return state
    sub = None if state.run is None else state.run.sub
    return sub if sub is not None and sub.call_id == delegation else None


def _apply_in_run(state: _Fold, run: _Run, event: Event, data: _RunEvent) -> None:
    sub = run.sub
    if isinstance(data, Delegable) and data.delegation is not None:
        if sub is None or sub.call_id != data.delegation:
            return
        _apply_to(state, sub, sub.run, event, data)
        # What a sub-agent uses is the run's to pay for, and its tools may change files.
        if isinstance(data, ModelCompleted):
            run.delegated_steps += 1
            run.add_usage(data.usage)
        elif isinstance(data, ToolStarted):
            sub.start(data.call_id)
    elif (
        isinstance(data, ApprovalResolved)
        and sub is not None
        and sub.run.calls.proposed(data.call_id) is not None
    ):
        _apply_to(state, sub, sub.run, event, data)  # input does not say which one it is for
    else:
        _apply_to(state, state, run, event, data)


def _apply_to(state: _Fold, talk: _Fold | _Sub, run: _Run, event: Event, data: _RunEvent) -> None:
    """Apply an event to one conversation: `talk` holds its transcript, `run` its calls."""
    seq = event.seq
    match data:
        case ModelRequested():
            run.model_call = data
            _turn_to(run, data.endpoint)
        case ModelCompleted():
            _model_completed(state, talk, run, seq, data)
        case ModelFailed():
            _model_failed(run, data, event.ts)
        case ToolRequested():
            _tool_requested(talk, run, seq, data)
        case ApprovalRequested():
            run.calls.asked(data.call_id)
        case ApprovalResolved():
            _approval_resolved(state, run, data)
        case ToolStarted():
            _tool_started(run, event, data)
        case ToolCompleted():
            if run.sub is not None and run.sub.call_id == data.call_id:
                _close_delegation(run, run.sub)
            _tool_completed(state, talk, run, seq, data)
        case GuardIntervened():
            _intervened(run, data)
            talk.entries.add(Entry(seq, HarnessNote(text=data.note)))
        case FilesProbed():
            run.probed = data
        case CheckCompleted():
            run.check_results.append(data)


def _tool_started(run: _Run, event: Event, data: ToolStarted) -> None:
    run.calls.started(data.call_id, data.attempt)
    pending = run.calls.proposed(data.call_id)
    if pending is None or pending.call.name != DELEGATE_TOOL or run.nested or run.sub is not None:
        return
    # The task stands where the sub-agent reads what its user says, and the model wrote it.
    task = pending.call.args.get("task")
    turn = UserTurn(message_id=data.call_id, text=quoted(task if isinstance(task, str) else ""))
    own = OpenRun(
        run_id=run.run_id,
        started_at=run.started_at,
        endpoint=run.endpoint,
        messages=1,
        faults=run.faults,
        nested=True,
    )
    run.sub = _Sub(Delegation(data.call_id, event.ts, (Entry(event.seq, turn),), own))


def _close_delegation(run: _Run, sub: _Sub) -> None:
    """A run goes on with the model server its sub-agent ended with, and learns that it is away.
    A fault of the sub-agent's own request (its prompt does not fit, say) ends with it."""
    run.endpoint = sub.run.endpoint
    faults = sub.run.faults
    run.faults = faults if faults is not None and faults.error.retryable else None
    run.sub = None


def _deliver(state: _Fold, seq: int, message_id: str) -> None:
    message = state.queued.take(message_id)
    if message is None:
        return
    run = state.run
    if run is not None:
        run.restate(message.checks)
        run.named = named_files(message.text, run.named)
        run.messages += 1
        # What the user says now is a new instruction. The stall guard judges the work on it
        # from the start, and an answer it had asked for without tools is no longer due.
        run.stall_triggers = 0
        run.actions = []
        run.forget_seen()
        if run.forced_answer == "due":
            run.forced_answer = None
    state.entries.add(Entry(seq, UserTurn(message_id=message.message_id, text=message.text)))
    if state.config.features.web:
        # An address the user wrote out is one the model may fetch: see `actions/grounding.py`.
        state.refs.add([Ref(kind=urls.KIND, value=url) for url in urls.found_in(message.text)])


def _compact(talk: _Fold | _Sub, data: ContextCompacted) -> None:
    if data.strategy == "elide":
        talk.entries.elide(data.elided_call_ids)
    elif data.summary is not None and data.summarized_upto_seq is not None:
        talk.entries.summarize(data.summarized_upto_seq, data.summary)


def _model_completed(
    state: _Fold, talk: _Fold | _Sub, run: _Run, seq: int, data: ModelCompleted
) -> None:
    state.chars_per_token = _corrected(state.chars_per_token, run.model_call, data)
    answer = None if data.calls else Answer(text=data.text, error=data.parse_error)
    empty = answer is not None and not answer.usable
    all_invalid = bool(data.calls) and all(c.invalid is not None for c in data.calls)
    if run.forced_answer == "due":
        run.forced_answer = None if answer is not None and answer.usable else "missed"
    for c in data.calls:
        run.calls.add(
            PendingCall(
                call=c.call, model_call_id=data.call_id, repairs=c.repairs, invalid=c.invalid
            )
        )
    if data.calls:
        run.called = run.called.union(c.call.name for c in data.calls)
    run.steps += 1
    run.add_usage(data.usage)
    run.model_call = None
    run.answer = answer
    run.empty_streak = run.empty_streak + 1 if empty else 0
    run.invalid_streak = run.invalid_streak + 1 if all_invalid else 0
    run.repair_noted = run.repair_noted and all_invalid
    run.faults = None
    state.answered_by = run.endpoint
    if data.calls or data.text.strip():
        step = AssistantStep(
            call_id=data.call_id,
            text=data.text,
            reasoning=data.reasoning,
            calls=tuple(c.call for c in data.calls),
        )
        talk.entries.add(Entry(seq, step))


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


def _turn_to(run: _Run, endpoint: str) -> None:
    """The run's model calls go to this endpoint now. The faults of another say nothing of it."""
    if endpoint != run.endpoint:
        run.endpoint, run.faults = endpoint, None


def _model_failed(run: _Run, data: ModelFailed, now: datetime) -> None:
    run.model_call = None
    if data.error.kind == "interrupted":  # the harness stopped the call; the model did not fail
        return
    if data.endpoint is not None:
        _turn_to(run, data.endpoint)
    before = run.faults
    run.faults = Faults(
        count=1 if before is None else before.count + 1,
        since=now if before is None else before.since,
        latest=now,
        error=data.error,
    )


def _tool_requested(talk: _Fold | _Sub, run: _Run, seq: int, data: ToolRequested) -> None:
    if data.origin == "model":
        run.calls.decided(data.call.call_id, data.decision, data.rule)
        return
    # A harness call is shown to the model as a step it took, so every tool result in the
    # transcript follows an assistant step that asked for it, whatever the protocol.
    run.calls.add(
        PendingCall(call=data.call, origin="harness", decision=data.decision, rule=data.rule)
    )
    step = AssistantStep(call_id=data.call.call_id, calls=(data.call,))
    talk.entries.add(Entry(seq, step))
    talk.briefed = True


def _approval_resolved(state: _Fold, run: _Run, data: ApprovalResolved) -> None:
    pending = run.calls.proposed(data.call_id)
    if pending is None:
        return
    if data.decision == "allow" and data.scope == "session":
        state.grant(pending.call.name)
    run.calls.resolved(data.call_id, data)


def _tool_completed(
    state: _Fold, talk: _Fold | _Sub, run: _Run, seq: int, data: ToolCompleted
) -> None:
    pending = run.calls.proposed(data.call_id)
    if pending is None:
        return
    output = data.output or (data.error.message if data.error is not None else "")
    if pending.origin == "model" and pending.invalid is None:
        run.acted(_Done(pending.call, data.ok, output), repeats=state.config.features.repeat_guard)
    run.calls.remove(data.call_id)
    outcome = ToolOutcome(call_id=data.call_id, name=pending.call.name, ok=data.ok, output=output)
    talk.entries.add(Entry(seq, outcome))
    state.refs.add(data.refs)


def _intervened(run: _Run, data: GuardIntervened) -> None:
    match data.kind:
        case "stall":
            # Start counting afresh, so the next trigger needs new evidence after the note.
            # The event itself says whether it took the tools away, so a log recorded with that
            # switched off, or before it existed, folds to the requests it was recorded with.
            run.stall_triggers += 1
            run.actions = []
            if data.detail.get("final_only") is True:
                run.forced_answer = "due"
        case "repair_limit":
            run.repair_noted = True
        case "check_failed":
            run.check_rounds += 1
            run.check_results = []
            run.answer = None
        case "empty_output":
            run.answer = None
        case "missing_file":
            run.files_noted = True
            run.answer = None


@dataclass(frozen=True, slots=True)
class _Done:
    """A finished tool call of the model that has not been made into an `Action` yet. Without
    features.repeat_guard only the last few calls of a run are ever compared, so the hashing
    waits until the state is frozen and is done for those alone."""

    call: ToolCall
    ok: bool
    output: str

    def action(self) -> Action:
        return Action(
            description=describe(self.call),
            signature=_signature(self.call, self.ok, self.output),
            ok=self.ok,
        )


def _signature(call: ToolCall, ok: bool, output: str) -> str:
    result = hashlib.sha256(f"{ok}\n{output}".encode()).hexdigest()
    return hashlib.sha256(f"{call.name}\n{canonical(call.args)}\n{result}".encode()).hexdigest()


# ---------------------------------------------------------------------------- builders
#
# A state while it is folded. Each builder starts from the frozen value, takes changes in
# place and gives back a frozen value. What they share: no change reads through everything the
# builder holds, so a long log costs its length and not its length squared.


class _Fold:
    """A SessionState being built. A field added to `SessionState` is added here and in
    `freeze`."""

    __slots__ = (
        "_grants",
        "_new_grants",
        "answered_by",
        "briefed",
        "cancel_requested",
        "chars_per_token",
        "config",
        "entries",
        "last_snapshot_id",
        "last_ts",
        "notes_shown",
        "offered",
        "queued",
        "refs",
        "run",
        "runs",
        "seq",
    )

    def __init__(self, state: SessionState) -> None:
        self.seq = state.seq
        self.config = state.config
        self.entries = _Transcript(state.entries)
        self.queued = _Queue(state.queued)
        self.run = None if state.run is None else _Run(state.run)
        self.runs = state.runs
        self.refs = _Refs(state.refs)
        self._grants = state.grants
        self._new_grants: set[str] = set()
        self.cancel_requested = state.cancel_requested
        self.last_snapshot_id = state.last_snapshot_id
        self.last_ts = state.last_ts
        self.chars_per_token = state.chars_per_token
        self.briefed = state.briefed
        self.notes_shown = state.notes_shown
        self.answered_by = state.answered_by
        self.offered = state.offered

    def granted(self, tool: str) -> bool:
        return tool in self._new_grants or tool in self._grants

    def grant(self, tool: str) -> None:
        self._new_grants.add(tool)

    def freeze(self) -> SessionState:
        return SessionState(
            seq=self.seq,
            config=self.config,
            entries=self.entries.freeze(),
            queued=self.queued.freeze(),
            run=None if self.run is None else self.run.freeze(),
            runs=self.runs,
            refs=self.refs.freeze(),
            grants=self._grants | self._new_grants if self._new_grants else self._grants,
            cancel_requested=self.cancel_requested,
            last_snapshot_id=self.last_snapshot_id,
            last_ts=self.last_ts,
            chars_per_token=self.chars_per_token,
            briefed=self.briefed,
            notes_shown=self.notes_shown,
            answered_by=self.answered_by,
            offered=self.offered,
        )


class _Run:
    """An OpenRun being built. A field added to `OpenRun` is added here and in `freeze`."""

    __slots__ = (
        "_checks",
        "_named_checks",
        "_seen",
        "_seen_now",
        "_usage",
        "actions",
        "answer",
        "cached_tokens",
        "called",
        "calls",
        "check_results",
        "check_rounds",
        "completion_tokens",
        "delegated_steps",
        "empty_streak",
        "endpoint",
        "faults",
        "files_noted",
        "forced_answer",
        "invalid_streak",
        "messages",
        "model_call",
        "named",
        "nested",
        "probed",
        "prompt_tokens",
        "repair_noted",
        "run_id",
        "stall_triggers",
        "started_at",
        "steps",
        "sub",
        "waited_s",
    )

    def __init__(self, run: OpenRun) -> None:
        self.run_id = run.run_id
        self.started_at = run.started_at
        self.endpoint = run.endpoint
        self.messages = run.messages
        self.steps = run.steps
        self._usage = run.usage
        self.prompt_tokens = run.usage.prompt_tokens
        self.completion_tokens = run.usage.completion_tokens
        self.cached_tokens = run.usage.cached_tokens
        self._checks = run.checks
        self._named_checks: dict[str, Check] | None = None  # by name, once a message came
        self.check_results = list(run.check_results)
        self.check_rounds = run.check_rounds
        self.named = run.named
        self.probed = run.probed
        self.files_noted = run.files_noted
        self.waited_s = run.waited_s
        self.calls = _Calls(run.calls)
        self.model_call = run.model_call
        self.answer = run.answer
        self.empty_streak = run.empty_streak
        self.invalid_streak = run.invalid_streak
        self.repair_noted = run.repair_noted
        self.faults = run.faults
        self.actions: list[Action | _Done] = list(run.actions)
        self._seen = run.seen
        self._seen_now: set[str] = set()  # signatures added while folding
        self.called = run.called
        self.stall_triggers = run.stall_triggers
        self.forced_answer = run.forced_answer
        self.nested = run.nested
        self.delegated_steps = run.delegated_steps
        self.sub = None if run.sub is None else _Sub(run.sub)

    def add_usage(self, usage: Usage) -> None:
        self.prompt_tokens += usage.prompt_tokens
        self.completion_tokens += usage.completion_tokens
        self.cached_tokens += usage.cached_tokens

    def restate(self, checks: Iterable[Check]) -> None:
        """Take the checks of a delivered message. A later message can restate a check: one
        command per name, the newest, in the place the name first had."""
        if self._named_checks is None:
            self._named_checks = {check.name: check for check in self._checks}
        for check in checks:
            self._named_checks[check.name] = check

    def acted(self, done: _Done, *, repeats: bool) -> None:
        """With `repeats` (features.repeat_guard) every call is hashed as it finishes, to tell
        whether an earlier call of the run had the same signature."""
        kept: Action | _Done = done
        if repeats:
            action = done.action()
            signature = action.signature
            repeated = signature in self._seen or signature in self._seen_now
            self._seen_now.add(signature)
            kept = replace(action, repeated=repeated)
        self.actions.append(kept)
        del self.actions[:-ACTION_WINDOW]

    def forget_seen(self) -> None:
        self._seen = frozenset()
        self._seen_now = set()

    def freeze(self) -> OpenRun:
        named = self._named_checks
        usage = self._usage
        if (self.prompt_tokens, self.completion_tokens, self.cached_tokens) != (
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.cached_tokens,
        ):
            usage = Usage(
                prompt_tokens=self.prompt_tokens,
                completion_tokens=self.completion_tokens,
                cached_tokens=self.cached_tokens,
            )
        return OpenRun(
            run_id=self.run_id,
            started_at=self.started_at,
            endpoint=self.endpoint,
            messages=self.messages,
            steps=self.steps,
            usage=usage,
            checks=self._checks if named is None else tuple(named.values()),
            check_results=tuple(self.check_results),
            check_rounds=self.check_rounds,
            named=self.named,
            probed=self.probed,
            files_noted=self.files_noted,
            waited_s=self.waited_s,
            calls=self.calls.freeze(),
            model_call=self.model_call,
            answer=self.answer,
            empty_streak=self.empty_streak,
            invalid_streak=self.invalid_streak,
            repair_noted=self.repair_noted,
            faults=self.faults,
            actions=tuple(
                done if isinstance(done, Action) else done.action() for done in self.actions
            ),
            seen=self._seen | self._seen_now if self._seen_now else self._seen,
            called=self.called,
            stall_triggers=self.stall_triggers,
            forced_answer=self.forced_answer,
            nested=self.nested,
            delegated_steps=self.delegated_steps,
            sub=None if self.sub is None else self.sub.freeze(),
        )


class _Sub:
    """A Delegation being built. A field added to `Delegation` is added here and in `freeze`."""

    __slots__ = ("briefed", "call_id", "entries", "run", "started_at", "tools_started")

    def __init__(self, sub: Delegation) -> None:
        self.call_id = sub.call_id
        self.started_at = sub.started_at
        self.entries = _Transcript(sub.entries)
        self.run = _Run(sub.run)
        self.briefed = sub.briefed
        self.tools_started = sub.tools_started

    def start(self, call_id: str) -> None:
        pending = self.run.calls.proposed(call_id)
        if pending is not None:
            self.tools_started |= {pending.call.name}

    def freeze(self) -> Delegation:
        return Delegation(
            call_id=self.call_id,
            started_at=self.started_at,
            entries=self.entries.freeze(),
            run=self.run.freeze(),
            briefed=self.briefed,
            tools_started=self.tools_started,
        )


class _Noted:
    """What the log last said about every pending call with one id, and when: each `*_at`
    is the count of such notes when that one was made, 0 for none."""

    __slots__ = (
        "asked_at",
        "attempt",
        "decided_at",
        "decision",
        "latest",
        "resolution",
        "resolved_at",
        "rule",
        "started_at",
    )

    def __init__(self) -> None:
        self.latest = self.decided_at = self.asked_at = self.resolved_at = self.started_at = 0
        self.decision: Decision | None = None
        self.rule = ""
        self.resolution: ApprovalResolved | None = None
        self.attempt = 0


class _Calls:
    """The pending calls of a run, in the order they were proposed.

    Events name a call by its id, and nothing keeps an id from being pending many times over
    (a model can repeat one, and so can an imported log). An event that changes "the calls
    with this id" is therefore noted once per id, and a call takes the notes made after it
    was added when it is read: the event costs the same however many calls share the id.
    Calls are found by id through an index, and a removed call leaves a gap instead of moving
    the others.
    """

    __slots__ = ("_added_at", "_by_id", "_calls", "_first", "_noted", "_notes")

    def __init__(self, calls: tuple[PendingCall, ...]) -> None:
        self._calls: list[PendingCall | None] = []  # None where a call was removed
        self._added_at: list[int] = []  # per slot: the count of notes when its call was added
        self._first = 0  # no pending call lies before this slot
        self._by_id: dict[str, deque[int]] = {}  # call id -> the slots of its pending calls
        self._noted: dict[str, _Noted] = {}
        self._notes = 0
        for pending in calls:
            self.add(pending)

    def add(self, pending: PendingCall) -> None:
        self._by_id.setdefault(pending.call.call_id, deque()).append(len(self._calls))
        self._calls.append(pending)
        self._added_at.append(self._notes)

    def proposed(self, call_id: str) -> PendingCall | None:
        """The first pending call with this id as it was added, without the notes made since:
        what was asked for, by whom, and whether it can run at all do not change."""
        slots = self._by_id.get(call_id)
        return self._calls[slots[0]] if slots else None

    def remove(self, call_id: str) -> None:
        """Drop the first pending call with this id, which must exist."""
        self._calls[self._by_id[call_id].popleft()] = None

    def awaited(self) -> str | None:
        """The tool of the call that is handled next, when that call needs an approval, the
        user was asked for it and has not answered. None when the run is not held up so."""
        while self._first < len(self._calls) and self._calls[self._first] is None:
            self._first += 1
        if self._first == len(self._calls):
            return None
        pending, noted = self._with_notes(self._first)
        decision, asked, resolution = (
            pending.decision,
            pending.approval_requested,
            pending.resolution,
        )
        if noted is not None:
            added_at = self._added_at[self._first]
            if noted.decided_at > added_at:
                decision = noted.decision
            asked = asked or noted.asked_at > added_at
            if noted.resolved_at > added_at:
                resolution = noted.resolution
        return pending.call.name if decision == "ask" and asked and resolution is None else None

    def decided(self, call_id: str, decision: Decision, rule: str) -> None:
        if (noted := self._note(call_id)) is not None:
            noted.decided_at, noted.decision, noted.rule = self._notes, decision, rule

    def asked(self, call_id: str) -> None:
        if (noted := self._note(call_id)) is not None:
            noted.asked_at = self._notes

    def resolved(self, call_id: str, resolution: ApprovalResolved) -> None:
        if (noted := self._note(call_id)) is not None:
            noted.resolved_at, noted.resolution = self._notes, resolution

    def started(self, call_id: str, attempt: int) -> None:
        if (noted := self._note(call_id)) is not None:
            noted.started_at, noted.attempt = self._notes, attempt

    def freeze(self) -> tuple[PendingCall, ...]:
        return tuple(
            self._frozen(slot)
            for slot in range(self._first, len(self._calls))
            if self._calls[slot] is not None
        )

    def _note(self, call_id: str) -> _Noted | None:
        """Where to write down a change to every pending call with this id. None when no
        call with it is pending: then the event changes nothing."""
        if not self._by_id.get(call_id):
            return None
        noted = self._noted.get(call_id)
        if noted is None:
            noted = self._noted[call_id] = _Noted()
        self._notes += 1
        noted.latest = self._notes
        return noted

    def _with_notes(self, slot: int) -> tuple[PendingCall, _Noted | None]:
        """The call in this slot as it was added, and the notes for its id if any of them
        was made after that."""
        pending = self._calls[slot]
        assert pending is not None
        noted = self._noted.get(pending.call.call_id)
        if noted is None or noted.latest <= self._added_at[slot]:
            return pending, None
        return pending, noted

    def _frozen(self, slot: int) -> PendingCall:
        pending, noted = self._with_notes(slot)
        if noted is None:
            return pending
        added_at = self._added_at[slot]
        decided = noted.decided_at > added_at
        return replace(
            pending,
            decision=noted.decision if decided else pending.decision,
            rule=noted.rule if decided else pending.rule,
            approval_requested=pending.approval_requested or noted.asked_at > added_at,
            resolution=noted.resolution if noted.resolved_at > added_at else pending.resolution,
            attempt=noted.attempt if noted.started_at > added_at else pending.attempt,
        )


class _Queue:
    """User messages the model has not been shown yet, oldest first.

    A delivery names a message by id. It takes the first message with that id out of the
    queue, wherever the queue holds that very message. Both are looked up in an index made on
    the first delivery, so delivering a long queue costs one step per message.
    """

    __slots__ = ("_by_id", "_messages", "_places", "_start")

    def __init__(self, queued: tuple[UserMessage, ...]) -> None:
        self._start = queued
        # None while the queue is still exactly `_start`; a taken message leaves a None.
        self._messages: list[UserMessage | None] | None = None
        self._by_id: dict[str, deque[int]] | None = None  # message id -> slots, oldest first
        self._places: dict[int, list[int]] = {}  # id() of a queued message -> its slots

    def add(self, message: UserMessage) -> None:
        messages = self._changed()
        if self._by_id is not None:
            self._index(self._by_id, len(messages), message)
        messages.append(message)

    def take(self, message_id: str) -> UserMessage | None:
        messages = self._changed()
        if self._by_id is None:
            self._by_id = {}
            for slot, queued in enumerate(messages):
                if queued is not None:
                    self._index(self._by_id, slot, queued)
        slots = self._by_id.get(message_id)
        while slots and messages[slots[0]] is None:
            slots.popleft()
        if not slots:
            return None
        message = messages[slots[0]]
        assert message is not None
        for slot in self._places.pop(id(message)):
            messages[slot] = None
        return message

    def freeze(self) -> tuple[UserMessage, ...]:
        if self._messages is None:
            return self._start
        return tuple(message for message in self._messages if message is not None)

    def _changed(self) -> list[UserMessage | None]:
        if self._messages is None:
            self._messages = list(self._start)
        return self._messages

    def _index(self, by_id: dict[str, deque[int]], slot: int, message: UserMessage) -> None:
        by_id.setdefault(message.message_id, deque()).append(slot)
        self._places.setdefault(id(message), []).append(slot)


class _Refs:
    """The reference table: per kind, the values the session has been shown, oldest first: by
    tool results, web addresses by the user as well, and notes by its start."""

    __slots__ = ("_kinds", "_start")

    def __init__(self, table: RefTable) -> None:
        self._start = table
        # kind -> its values in order and as a set, or None for a kind that is still as in
        # `_start`. The whole of it is None until references come in.
        self._kinds: dict[str, tuple[list[str], set[str]] | None] | None = None

    def add(self, refs: Sequence[Ref]) -> None:
        if not refs:
            return
        if self._kinds is None:
            self._kinds = dict.fromkeys(self._start)
        for ref in refs:
            known = self._kinds.get(ref.kind)
            if known is None:
                start = self._start.get(ref.kind, ())
                known = self._kinds[ref.kind] = (list(start), set(start))
            values, seen = known
            if ref.value not in seen:
                seen.add(ref.value)
                values.append(ref.value)

    def freeze(self) -> RefTable:
        if self._kinds is None:
            return self._start
        return {
            kind: self._start[kind] if known is None else tuple(known[0])
            for kind, known in self._kinds.items()
        }


class _Placed:
    """A transcript entry and where it stands: places compare as the entries are ordered."""

    __slots__ = ("entry", "place")

    def __init__(self, place: tuple[int, int], entry: Entry) -> None:
        self.place = place
        self.entry: Entry | None = entry  # None once a summary has replaced it


class _Transcript:
    """The transcript entries while they are folded.

    Until the log compacts the transcript it only grows at its end, and is kept as a list.

    Compaction rewrites it. `elided` and `summarized` above define what comes out; done as
    they are written, each rewrite reads every entry, and a log may hold as many rewrites as
    entries. From the first compaction on, the entries are therefore kept so that a rewrite
    costs what it changes:

    - What the user said is never removed, changed or moved, so it is a list that only grows,
      with the highest seq so far beside each entry: where a summary's range ends among them
      is a binary search.
    - Everything else is a queue. A summary replaces all of it that lies before the end of its
      range, which is the front of the queue, and goes to the front itself.
    - Tool outputs that are not elided yet are indexed by call id.

    Each entry carries a place, a pair that orders it among all entries: (n, 0) for the n-th
    entry added, and for a summary the place of the entry it was put before with the second
    number one lower. `freeze` merges the two sequences by place.
    """

    __slots__ = (
        "_added",
        "_next",
        "_outputs",
        "_rest",
        "_said",
        "_said_at",
        "_said_upto",
        "_start",
    )

    def __init__(self, entries: tuple[Entry, ...]) -> None:
        self._start = entries
        self._added: list[Entry] = []
        self._rest: deque[_Placed] | None = None  # None until the first compaction
        self._said: list[Entry] = []
        self._said_at: list[int] = []  # the first number of each one's place
        self._said_upto: list[int] = []  # the highest seq among `_said` up to each one
        self._outputs: dict[str, list[_Placed]] = {}  # call id -> outputs not elided yet
        self._next = 0

    def add(self, entry: Entry) -> None:
        if self._rest is None:
            self._added.append(entry)
        else:
            self._put(self._rest, entry)

    def elide(self, call_ids: Sequence[str]) -> None:
        if not call_ids:
            return
        self._compactable()
        for call_id in call_ids:
            for placed in self._outputs.pop(call_id, ()):
                entry = placed.entry
                if entry is not None:
                    assert isinstance(entry.item, ToolOutcome)
                    placed.entry = Entry(entry.seq, _stubbed(entry.item))

    def summarize(self, upto_seq: int, text: str) -> None:
        rest = self._compactable()
        # The range ends before the first entry with a higher seq. Among what the user said
        # that is `limit`; an earlier one among the rest is found while the rest is dropped.
        said = bisect_right(self._said_upto, upto_seq)
        limit = (self._said_at[said], 0) if said < len(self._said) else None
        end = limit
        while rest and (limit is None or rest[0].place < limit):
            first = rest[0]
            assert first.entry is not None
            if first.entry.seq > upto_seq:
                end = first.place
                break
            rest.popleft()
            first.entry = None
        if end is None:
            place = (self._next, 0)
            self._next += 1
        else:
            place = (end[0], end[1] - 1)
        rest.appendleft(_Placed(place, Entry(upto_seq, Summary(text=text))))

    def freeze(self) -> tuple[Entry, ...]:
        if self._rest is None:
            return (*self._start, *self._added) if self._added else self._start
        merged: list[Entry] = []
        said = 0
        for placed in self._rest:
            while said < len(self._said) and (self._said_at[said], 0) < placed.place:
                merged.append(self._said[said])
                said += 1
            assert placed.entry is not None
            merged.append(placed.entry)
        merged.extend(self._said[said:])
        return tuple(merged)

    def _compactable(self) -> deque[_Placed]:
        if self._rest is None:
            self._rest = deque()
            for entry in (*self._start, *self._added):
                self._put(self._rest, entry)
        return self._rest

    def _put(self, rest: deque[_Placed], entry: Entry) -> None:
        at = self._next
        self._next += 1
        item = entry.item
        if isinstance(item, UserTurn):
            upto = max(self._said_upto[-1], entry.seq) if self._said_upto else entry.seq
            self._said.append(entry)
            self._said_at.append(at)
            self._said_upto.append(upto)
            return
        placed = _Placed((at, 0), entry)
        rest.append(placed)
        if isinstance(item, ToolOutcome) and not item.elided:
            self._outputs.setdefault(item.call_id, []).append(placed)

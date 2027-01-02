"""The session log schema: every durable fact about a session is one of these events.

Events are history. Fields may be added with defaults, never renamed, removed or re-typed. A
change to a model here ships with a migration in both stores: see `store/migrations`.
The JSON form is the same in the store, on the SSE stream and in exported sessions.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationInfo, model_validator


class Frozen(BaseModel):
    # JSON has no infinity and no NaN: written out they become null, which the same model then
    # refuses to read back. A number that cannot be stored is refused when it comes in.
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


# ---------------------------------------------------------------------------- session config

Protocol_ = Literal["auto", "native", "json"]
ActionProtocol = Literal["native", "json"]  # what `Protocol_` comes to for one request
Delivery = Literal["after_turn", "next_step", "interrupt"]
RunStatus = Literal["completed", "failed", "cancelled", "stalled", "budget_exhausted"]
CacheOutcome = Literal["hit", "miss", "n/a"]
FinishReason = Literal["stop", "tool_calls", "length"]
PermissionMode = Literal["auto", "ask", "readonly"]
Decision = Literal["allow", "ask", "deny"]
Origin = Literal["model", "harness"]  # who asked for a tool call
# Switches that came after sessions had been stored: see `Features._as_recorded`.
_LATER_SWITCHES = ("repeat_guard", "stall_hint", "full_listing", "named_files", "match_context")


class Budgets(Frozen):
    max_steps: int = 40
    max_tokens: int = 400_000  # prompt + completion tokens summed over the run
    max_seconds: int = 1800
    tool_timeout_s: float = 120
    max_tool_output_chars: int = 12_000  # longer outputs are cut and saved to a workspace file
    max_check_rounds: int = 2  # how many times failed completion checks send the model back to work
    max_subagent_steps: int = 15  # model steps one sub-agent may take; they count against max_steps


class Features(Frozen):
    """Every harness behaviour that can be switched. `singletree bench` measures these per model."""

    protocol: Protocol_ = "auto"  # how the model states its action; auto picks from capabilities
    grounding: Literal["off", "validate", "constrain"] = "constrain"
    repair: bool = True  # fix malformed calls before asking the model again
    stall_guard: bool = True
    final_on_stall: bool = True  # the second stall takes the tools away and asks for the answer
    repeat_guard: bool = True  # also a stall: 6 calls in a row that each repeat an earlier one
    stall_hint: bool = True  # a stall note names the tools the model has not used in the run
    env_brief: bool = True  # show the workspace layout before the first model call
    full_listing: bool = True  # list_files shows a small tree whole, whatever the depth asked
    compaction: Literal["off", "elide", "elide_then_summarize"] = "elide_then_summarize"
    verify_completion: bool = True  # run the user's checks before accepting a final answer
    named_files: bool = True  # before that, look for the files the request names, note once
    match_context: bool = True  # an edit_file old_text found more than once: the line above each
    snapshots: bool = True  # record the workspace after each mutating tool call
    web: bool = False  # offer the web tools the server has on; a bench sweeps it only if named
    memory: bool = False  # notes kept across sessions, where the server keeps them
    subagents: bool = False  # offer `delegate`: a part of the task goes to a fresh context
    # Names of configured MCP servers whose tools the session uses. Not written while empty: a
    # session without them stays readable field for field.
    mcp: tuple[str, ...] = Field(default=(), exclude_if=lambda names: not names)

    @model_validator(mode="before")
    @classmethod
    def _as_recorded(cls, data: Any, info: ValidationInfo) -> Any:
        """Stored JSON (a `session.created` event, a session's config column, an export) is
        written with every switch. One that has no value for a later switch was written before
        that switch existed, and reads it as off: the session goes on, and replays, as it was
        recorded. Switches set in code or from a request's parsed body get the defaults."""
        if info.mode == "json" and isinstance(data, dict):
            return {**dict.fromkeys(_LATER_SWITCHES, False), **data}
        return data


class SessionConfig(Frozen):
    model: str = "default"  # name of a configured endpoint
    system_prompt: str = ""  # added after the built-in prompt
    permission_mode: PermissionMode = "auto"
    tools: tuple[str, ...] | None = None  # None leaves every tool the session is offered
    features: Features = Features()
    budgets: Budgets = Budgets()
    temperature: float = 0.2
    seed: int | None = None


class Check(Frozen):
    """A completion check: a shell command run in the sandbox. Exit code 0 means it passed."""

    name: str
    command: str
    timeout_s: float = 120


# ---------------------------------------------------------------------------- shared value types


class Usage(Frozen):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0  # prompt tokens the server did not have to process again


class Timing(Frozen):
    queue_ms: float = 0  # waiting for an inference slot
    ttft_ms: float | None = None  # request sent until the first token
    total_ms: float = 0


class ErrorInfo(Frozen):
    kind: str  # machine-readable, e.g. "timeout", "invalid_arguments", "denied", "interrupted"
    message: str
    retryable: bool = False


class ToolCall(Frozen):
    call_id: str
    name: str
    args: dict[str, JsonValue]


class ProposedCall(Frozen):
    """A tool call as the harness will run it, plus what had to be done to the model's output."""

    call: ToolCall
    repairs: tuple[str, ...] = ()  # one note per fix, empty when the model's output was used as is
    invalid: ErrorInfo | None = None  # set when the call cannot be run even after repair


class Ref(Frozen):
    """A value the environment has shown to exist, e.g. a file path a tool returned."""

    kind: str
    value: str


class ShownNote(Frozen):
    """A note of an earlier session, as a new session was shown it."""

    id: str
    text: str


class ToolSpec(Frozen):
    """A tool as a model is shown it, and what the harness has to know to run it."""

    name: str
    description: str
    parameters: dict[str, JsonValue]  # JSON Schema of type object
    mutating: bool = False  # changes the workspace or anything outside it
    idempotent: bool = True  # safe to run again if the harness crashed mid-call
    # parameter name -> reference kind it must name, e.g. {"path": "file"}
    ref_params: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------------------- events


class Delegable(Frozen):
    """An event that a sub-agent's work leaves in the log as the agent's own work does."""

    # The id of the `delegate` call whose sub-agent the event belongs to; None for the agent's
    # own. Not written while it is unset, so a log without sub-agents reads as it always did.
    delegation: str | None = Field(default=None, exclude_if=lambda delegation: delegation is None)


class SessionCreated(Frozen):
    type: Literal["session.created"] = "session.created"
    config: SessionConfig
    parent_id: str | None = None
    forked_at_seq: int | None = None


class UserMessage(Frozen):
    type: Literal["user.message"] = "user.message"
    message_id: str
    text: str
    delivery: Delivery = "after_turn"
    checks: tuple[Check, ...] = ()


class MessageDelivered(Frozen):
    """The point in the log where a queued user message became visible to the model."""

    type: Literal["message.delivered"] = "message.delivered"
    message_id: str


class RunStarted(Frozen):
    type: Literal["run.started"] = "run.started"
    run_id: str


class MemoryShown(Frozen):
    """The notes a session was shown before its first model call, newest first."""

    type: Literal["memory.shown"] = "memory.shown"
    notes: tuple[ShownNote, ...]


class ModelRequested(Delegable):
    type: Literal["model.requested"] = "model.requested"
    call_id: str
    run_id: str
    step: int
    endpoint: str
    model: str
    protocol: ActionProtocol
    enforced: bool  # the server constrains the output to the schema
    system_digest: str
    tools_digest: str
    messages_digest: str
    est_prompt_tokens: int
    grounded_params: int = 0  # arguments restricted to live references in this request


class ModelCompleted(Delegable):
    type: Literal["model.completed"] = "model.completed"
    call_id: str
    text: str = ""
    reasoning: str = ""
    calls: tuple[ProposedCall, ...] = ()
    finish_reason: FinishReason = "stop"
    usage: Usage = Usage()
    timing: Timing = Timing()
    slot: int | None = None
    cache: CacheOutcome = "n/a"
    raw: str | None = None  # the model's unparsed output, kept when it differs from text
    parse_error: ErrorInfo | None = None  # the output could not be read as an action


class ModelFailed(Delegable):
    type: Literal["model.failed"] = "model.failed"
    call_id: str
    error: ErrorInfo
    # Set when a call to a fallback endpoint failed before it could be requested: no
    # `model.requested` says then where the run had turned. Not written while it is unset: a
    # build from before the field refuses a log that has it, and a rollback must not lose every
    # session in which a model call failed.
    endpoint: str | None = Field(default=None, exclude_if=lambda endpoint: endpoint is None)
    # What the call had used when it broke off or was cut off, as far as the server can tell: a
    # model server gives its own count only at the end of an answer. None: nothing is known to
    # have been used, or the worker that made the call is gone and nobody can say.
    usage: Usage | None = Field(default=None, exclude_if=lambda usage: usage is None)


class ToolRequested(Delegable):
    type: Literal["tool.requested"] = "tool.requested"
    call: ToolCall
    origin: Origin = "model"
    model_call_id: str | None = None
    repairs: tuple[str, ...] = ()
    invalid: ErrorInfo | None = None
    decision: Decision = "allow"
    rule: str = ""  # which permission rule decided


class ToolsOffered(Frozen):
    """The tools a session is offered beyond the built-in ones, from here on, as the model is
    shown them. What they are can depend on things that are not in the log and can change, so
    they are part of it: a run is offered what is recorded here, and a replay needs nothing
    else. Recorded when it differs from the one before."""

    type: Literal["tools.offered"] = "tools.offered"
    tools: tuple[ToolSpec, ...] = ()
    # asked for by the session and without tools here: the name of a source of tools -> why
    unavailable: dict[str, str] = Field(default_factory=dict)


class ApprovalRequested(Delegable):
    type: Literal["approval.requested"] = "approval.requested"
    call_id: str
    summary: str


class ApprovalResolved(Frozen):
    type: Literal["approval.resolved"] = "approval.resolved"
    call_id: str
    decision: Literal["allow", "deny"]
    scope: Literal["once", "session"] = "once"
    note: str = ""


class ToolStarted(Delegable):
    type: Literal["tool.started"] = "tool.started"
    call_id: str
    attempt: int = 1


class ToolCompleted(Delegable):
    type: Literal["tool.completed"] = "tool.completed"
    call_id: str
    ok: bool
    output: str = ""
    error: ErrorInfo | None = None
    refs: tuple[Ref, ...] = ()
    duration_ms: float = 0
    truncated: bool = False
    full_output_path: str | None = None  # workspace file holding the uncut output


class WorkspaceSnapshotted(Delegable):
    type: Literal["workspace.snapshotted"] = "workspace.snapshotted"
    snapshot_id: str | None  # None: the workspace could not be recorded at this point
    call_id: str | None = None
    files_changed: int = 0
    reason: str = ""  # why it was not recorded: "too_large" or "failed"
    # Files the call made or changed that no tool result had named, such as the file a shell
    # command wrote. They join the references, so a later step can name them.
    refs: tuple[Ref, ...] = ()


class ContextCompacted(Delegable):
    type: Literal["context.compacted"] = "context.compacted"
    strategy: Literal["elide", "summarize"]
    elided_call_ids: tuple[str, ...] = ()
    summary: str | None = None
    summarized_upto_seq: int | None = None
    tokens_before: int
    tokens_after: int


class GuardIntervened(Delegable):
    type: Literal["guard.intervened"] = "guard.intervened"
    kind: Literal["stall", "repair_limit", "check_failed", "empty_output", "missing_file"]
    note: str  # shown to the model as a harness note
    detail: dict[str, JsonValue] = Field(default_factory=dict)


class FilesProbed(Frozen):
    """What the workspace held of the files the user's request names, looked at once in a run
    before its final answer is accepted. A replay reads it instead of a workspace."""

    type: Literal["files.probed"] = "files.probed"
    names: tuple[str, ...]  # named, and not known to exist from the references
    missing: tuple[str, ...] = ()  # nothing is at these paths
    # A missing name -> up to two files of the same name elsewhere in the workspace.
    found: dict[str, tuple[str, ...]] = Field(default_factory=dict)


class CheckCompleted(Frozen):
    type: Literal["check.completed"] = "check.completed"
    name: str
    ok: bool
    exit_code: int | None = None
    output: str = ""
    duration_ms: float = 0


class CancelRequested(Frozen):
    type: Literal["cancel.requested"] = "cancel.requested"
    reason: str = "user"


class RunCompleted(Frozen):
    type: Literal["run.completed"] = "run.completed"
    run_id: str
    status: RunStatus
    final_text: str = ""
    verified: bool | None = None  # completion checks: passed, failed, or none were given
    steps: int = 0
    usage: Usage = Usage()
    duration_ms: float = 0
    error: ErrorInfo | None = None


EventData = Annotated[
    SessionCreated
    | UserMessage
    | MessageDelivered
    | RunStarted
    | MemoryShown
    | ModelRequested
    | ModelCompleted
    | ModelFailed
    | ToolsOffered
    | ToolRequested
    | ApprovalRequested
    | ApprovalResolved
    | ToolStarted
    | ToolCompleted
    | WorkspaceSnapshotted
    | ContextCompacted
    | GuardIntervened
    | FilesProbed
    | CheckCompleted
    | CancelRequested
    | RunCompleted,
    Field(discriminator="type"),
]


class Event(Frozen):
    session_id: str
    seq: int  # 1-based, no gaps within a session
    ts: datetime  # UTC
    data: EventData


# ---------------------------------------------------------------------------- live items


# The `status` texts that say a model call waits. Each holds until the call's next status.
WAITING = ("queued", "retrying")


class Delta(Frozen):
    """A piece of in-flight output. Never stored; a client that missed it gets the final event.

    A `status` delta says where a model call stands, in `text`: `queued` when it has to wait
    for an inference slot, `retrying` when it is held back because the model server failed the
    call before it, `started` when such a wait is over, `done` when it has ended. A call that
    does not have to wait sends only the last. A `retrying` call is not in the log yet: its
    `model.requested` comes after the wait, with the same id.
    """

    type: Literal["delta"] = "delta"
    kind: Literal["text", "reasoning", "status"]
    call_id: str
    text: str
    # With `queued`: the calls that were already waiting for the endpoint when this one
    # joined them. The queue is fair across tenants, so it is not a place in a line.
    ahead: int | None = None


class Appended(Frozen):
    """Durable events up to `seq` can now be read from the store."""

    type: Literal["appended"] = "appended"
    seq: int


BusItem = Delta | Appended

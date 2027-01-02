"""Interfaces between the parts of Singletree.

Each part depends on this file and on `events.py`, never on another part's internals. That is
what lets the store, the model client, the sandbox and the scheduler be swapped or faked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence, Set
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal, Protocol

from pydantic import JsonValue

from singletree.config import EndpointConfig
from singletree.events import (
    ActionProtocol,
    Budgets,
    BusItem,
    Delta,
    ErrorInfo,
    Event,
    EventData,
    Features,
    FinishReason,
    Frozen,
    ProposedCall,
    Ref,
    RunStatus,
    SessionConfig,
    ShownNote,
    ToolCall,
    ToolsOffered,
    Usage,
)
from singletree.events import ToolSpec as ToolSpec  # recorded in logs, so it is defined there
from singletree.metrics import Metrics

# ---------------------------------------------------------------------------- errors


class SingletreeError(Exception):
    """Base class for errors the harness raises on purpose."""


class SeqConflict(SingletreeError):
    """An append expected a different head. Reload the log and decide again."""

    def __init__(self, head_seq: int) -> None:
        super().__init__(f"log head is {head_seq}")
        self.head_seq = head_seq


class LeaseLost(SingletreeError):
    """Another worker now owns this session. Stop writing to it."""


class NotFound(SingletreeError):
    pass


class QueueFull(SingletreeError):
    """Too many model calls are already waiting. The engine records it as a retryable model
    fault and calls again after its backoff; `retry_after_s` is the scheduler's estimate."""

    def __init__(self, retry_after_s: float) -> None:
        super().__init__("inference queue is full")
        self.retry_after_s = retry_after_s


class Overloaded(SingletreeError):
    """The store has more waiting for it than it can take: an operation could not even start
    within its deadline, so nothing was done. Callers should answer 503 with Retry-After, and
    whoever was reading a log can read on from where it was."""

    def __init__(self, retry_after_s: float) -> None:
        super().__init__("the store is overloaded")
        self.retry_after_s = retry_after_s


class ModelError(SingletreeError):
    """A model call failed. `retryable` says whether the same call may succeed if sent again.

    `hung` says that the call ran out of time and the server gave no part of an answer to this
    or any other call while it lasted. The scheduler then fails the calls that wait for a slot."""

    def __init__(self, kind: str, message: str, *, retryable: bool, hung: bool = False) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.hung = hung


class SandboxError(SingletreeError):
    """A sandbox operation failed for a reason the model can be told about."""


class SandboxUnavailable(SingletreeError):
    """The sandbox itself failed (no daemon, no image, a container that will not start).

    Nothing the model does can fix it, so tools let it propagate instead of reporting it.
    """


class SandboxBusy(SandboxUnavailable):
    """Every sandbox the deployment may run at once is in use (`sandbox.max_running`).

    Unlike the other faults of its base class this one passes by itself when a command
    somewhere ends, so a caller that can wait should try again shortly. Whoever knows only
    the base class treats it as one more way for the sandbox to be unavailable.
    """

    def __init__(self) -> None:
        super().__init__("Every sandbox that may run at once is in use.")


# ---------------------------------------------------------------------------- store

# Where a session stands in the work queue, which is not always what its log would suggest:
# - running: a worker holds its lease.
# - queued: it was woken and waits for a worker, or for its tenant to get under its cap.
# - waiting: a worker stopped at something only a person can give (an approval).
# - idle: no worker has it and none will take it until new input wakes it. That is so
#   whatever the log holds: a session made by import is idle even if its log has a message
#   that no run picked up, because an import never starts work.
SessionStatus = Literal["idle", "queued", "running", "waiting"]


class Tenant(Frozen):
    id: str
    name: str
    created_at: datetime
    email: str | None = None  # what the admin page shows next to the name


class ApiKey(Frozen):
    id: str
    tenant_id: str
    label: str
    prefix: str  # first characters of the secret, safe to show
    created_at: datetime
    last_used_on: date | None = None  # the last day (UTC) a request came with it


class TenantUsage(Frozen):
    """What a tenant used over a number of days."""

    sessions: int  # created, forks and imports included
    runs: int  # started
    # Runs that ended, by outcome. The run a fork cuts short is closed in the fork, so it is
    # one more `cancelled` there without having been started there.
    completed: int
    failed: int
    cancelled: int
    stalled: int
    budget_exhausted: int
    # Of the model calls in the logs, also of one that ended before its answer did, as far as is
    # known. What was copied by a fork or an import is not counted, and neither is the call that
    # summarises a long context: no event has its usage.
    prompt_tokens: int
    completion_tokens: int


# What the admin page reads, over all tenants. A tenant is *active* on a day (UTC) when a
# session of theirs was created or a run of theirs started that day.


class TenantCounts(Frozen):
    total: int
    with_email: int
    new_today: int  # created on the day asked about
    new_7d: int  # on it or one of the 6 days before
    new_30d: int  # on it or one of the 29 days before


class ActiveTenants(Frozen):
    today: int  # active on the day asked about
    week: int  # on it or one of the 6 days before
    month: int  # on it or one of the 29 days before


class DayUsage(TenantUsage):
    """What was used on one day, and by how many tenants that were active then."""

    active_tenants: int


class LiveSession(Frozen):
    session_id: str
    tenant_id: str
    tenant_name: str
    status: Literal["queued", "running"]
    since: datetime  # when the session last changed


class LiveSessions(Frozen):
    total: int  # sessions kept, in any state
    queued: int
    running: int
    tenants: int  # with a session queued or running
    oldest: tuple[LiveSession, ...]  # of the queued and running, those unchanged the longest


class TenantStats(Frozen):
    tenant: Tenant
    last_active_day: date | None
    active_now: bool  # has a session queued or running
    sessions: int  # kept now
    keys: int  # that have not been revoked
    runs_30d: int  # started on the day asked about or one of the 29 days before
    tokens_30d: int  # prompt and completion, of the same days


TenantSort = Literal["last_active", "name", "created", "runs", "tokens"]
type TenantPlace = tuple[str | datetime | int, str]


def tenant_place(stats: TenantStats, sort: TenantSort) -> TenantPlace:
    """Where a tenant stands in a list sorted by `sort`: in the order of this value as Python
    compares it, text by code point, and then of the id."""
    match sort:
        case "name":
            return stats.tenant.name.casefold(), stats.tenant.id
        case "created":
            return stats.tenant.created_at, stats.tenant.id
        case "runs":
            return stats.runs_30d, stats.tenant.id
        case "tokens":
            return stats.tokens_30d, stats.tenant.id
        case _:  # last_active, and a tenant never active sorts as the earliest
            day = stats.last_active_day
            return "" if day is None else day.isoformat(), stats.tenant.id


class TenantPage(Frozen):
    total: int  # every tenant
    matching: int  # those the search finds
    stats: tuple[TenantStats, ...]


class AdminSession(Frozen):
    """A sign-in to the admin page that has neither run out nor been ended."""

    email: str
    created_at: datetime
    expires_at: datetime


class BrowserSession(Frozen):
    """A person's sign-in through the identity provider that has neither run out nor been
    ended."""

    tenant_id: str
    email: str  # in the form `emails.compared` gives
    name: str
    verified: bool  # the provider said the address is the person's
    created_at: datetime
    expires_at: datetime


class PendingSignIn(Frozen):
    """What a sign-in that has left for the identity provider needs when it comes back."""

    nonce: str  # that the ID token must carry
    verifier: str  # of PKCE
    return_to: str  # a path of this deployment


class SessionRecord(Frozen):
    id: str
    tenant_id: str
    title: str
    status: SessionStatus  # queued: has unprocessed input; running: a worker holds the lease
    config: SessionConfig
    head_seq: int
    created_at: datetime
    updated_at: datetime
    parent_id: str | None = None
    forked_at_seq: int | None = None


# How much of a session's first message `list_family` returns.
FIRST_MESSAGE_CHARS = 200


class RunOutcome(Frozen):
    """How a run ended, as its `run.completed` says."""

    status: RunStatus
    verified: bool | None


class FamilyMember(Frozen):
    """A session among those forked from one another, with what sets it apart from the session
    it was forked from: the first message after `forked_at_seq` in each of the two logs, and
    how the run ended that answered it. Up to that point the logs are the same. In a session
    that is not a fork the first message is the first of all.

    The run that answered a message is the one that ended in the first `run.completed` after
    the message was delivered. The first `run.completed` after the message itself can be that
    of a run which was still open when the message came: the one that a fork from the middle
    of a run has to close, or one that the message had to wait for."""

    session: SessionRecord
    first_message: str | None  # its first FIRST_MESSAGE_CHARS characters
    first_message_seq: int | None  # in the session's own log; None without a message
    first_run: RunOutcome | None  # None: the message was not delivered, or its run is open
    # The same of the first message after `forked_at_seq` in the parent's log. None too for a
    # session that is not a fork, and when the tenant has no session `parent_id` (any more).
    left_run: RunOutcome | None


NoteAuthor = Literal["model", "user"]


class Note(Frozen):
    """A note that a tenant's sessions keep across sessions."""

    id: str
    tenant_id: str
    text: str
    created_at: datetime
    written_by: NoteAuthor
    session_id: str | None  # the session it was saved in; None for one the user added


class EventStore(Protocol):
    """Durable sessions, their logs, and the work queue. One implementation per database."""

    async def migrate(self) -> None: ...
    async def close(self) -> None: ...

    async def create_tenant(self, name: str, *, email: str | None = None) -> Tenant: ...
    async def set_tenant_email(self, tenant_id: str, email: str | None) -> None:
        """Set or, with None, clear it. Raise NotFound when there is no such tenant."""
        ...

    async def get_tenant(self, tenant_id: str) -> Tenant | None: ...
    async def get_tenant_by_name(self, name: str) -> Tenant | None:
        """Names are not unique: return the oldest tenant with this name, so that processes
        which raced to create a tenant all settle on the same one."""
        ...

    async def list_tenants(self) -> list[Tenant]:
        """Every tenant, oldest first."""
        ...

    async def delete_tenant(self, tenant_id: str) -> bool:
        """Delete the tenant with its keys, its notes and its usage. Raise NotFound when there
        is none.

        False, and nothing is deleted, while it has sessions: they have files that no store
        knows of, so `deletion.delete_tenant` deletes those first. After True no session can
        be created for it any more."""
        ...

    async def create_api_key(self, tenant_id: str, *, label: str = "") -> tuple[ApiKey, str]:
        """Return the key record and the secret. Only a hash of the secret is stored."""
        ...

    async def get_api_key(self, key_id: str) -> ApiKey | None: ...
    async def resolve_api_key(self, secret: str) -> ApiKey | None:
        """The key with this secret, which is noted as used today. Every request asks this, so
        only the first of a day writes."""
        ...

    async def revoke_api_key(self, key_id: str) -> None:
        """Raise NotFound when no key has this id."""
        ...

    async def list_api_keys(self, tenant_id: str) -> list[ApiKey]:
        """The tenant's keys that have not been revoked, oldest first."""
        ...

    # Notes outlive the session they were saved in. A note's text is one line (`notes.py`).

    async def add_note(
        self,
        tenant_id: str,
        text: str,
        *,
        written_by: NoteAuthor,
        session_id: str | None = None,
        limit: int,
    ) -> tuple[Note, bool] | None:
        """Keep a note: the note and True, or the tenant's note with this very text and False
        when there is one. None, and nothing is kept, when the tenant has `limit` notes. Raise
        NotFound when there is no such tenant."""
        ...

    async def list_notes(
        self, tenant_id: str, *, limit: int | None = None, before: str | None = None
    ) -> list[Note]:
        """Newest first. `before` is a note id used as the paging cursor."""
        ...

    async def delete_note(self, tenant_id: str, note_id: str) -> bool:
        """False when the tenant has no note with this id."""
        ...

    async def delete_notes(self, tenant_id: str) -> None: ...

    async def create_session(
        self,
        tenant_id: str,
        config: SessionConfig,
        *,
        title: str = "",
        parent_id: str | None = None,
        forked_at_seq: int | None = None,
        events: Sequence[EventData] = (),
    ) -> SessionRecord:
        """Create a session whose log starts with `session.created`, followed by `events`.
        Raise NotFound when there is no such tenant, however recently it was deleted."""
        ...

    async def get_session(
        self, session_id: str, *, tenant_id: str | None = None
    ) -> SessionRecord | None:
        """Return None when missing, or when `tenant_id` is given and does not own the session."""
        ...

    async def list_sessions(
        self, tenant_id: str, *, limit: int = 50, before: str | None = None
    ) -> list[SessionRecord]:
        """Newest first. `before` is a session id used as the paging cursor."""
        ...

    async def count_sessions(self, tenant_id: str) -> int:
        """How many sessions the tenant has, whatever their status."""
        ...

    async def list_family(
        self, tenant_id: str, session_id: str, *, limit: int
    ) -> list[FamilyMember]:
        """The tenant's sessions that are related to this one by forks: the root, which is the
        last session met on the way from parent to parent, and every session forked from it,
        directly or through other forks. Empty when the tenant has no such session.

        A deleted session ends that way up and is not passed on the way down. So a fork whose
        parent was deleted is the root of a family of its own.

        The `limit` sessions nearest to the root are returned, fewest forks away first, then by
        `forked_at_seq`, `created_at` and id: a parent always comes before its forks. No log
        is read through for this, however long it is."""
        ...

    async def list_idle_sessions(self, before: datetime, *, limit: int) -> list[str]:
        """Sessions of any tenant whose log last grew before this moment and that no worker has
        or is due to take, the longest idle first."""
        ...

    async def delete_session(self, session_id: str, *, idle_since: datetime | None = None) -> bool:
        """Delete the session and its log, and note in the same step that its files are still
        there. From then on nobody finds it, and an append to it raises NotFound.

        idle_since: only when `list_idle_sessions` would still list it for this moment.

        False when nothing was deleted: it was gone already, or not idle any more."""
        ...

    async def list_deleted_sessions(self, tenant_id: str | None = None) -> list[str]:
        """Deleted sessions, of this tenant or of all, whose files nobody has reported gone."""
        ...

    async def forget_session(self, session_id: str) -> None:
        """The files of a deleted session are gone as well: nothing is left to be done."""
        ...

    async def set_title(self, session_id: str, title: str) -> None: ...

    async def append(
        self,
        session_id: str,
        events: Sequence[EventData],
        *,
        expected_seq: int | None = None,
        writer: str | None = None,
        wake: bool = False,
        dedupe_key: str | None = None,
    ) -> list[Event]:
        """Append atomically and return the stored events.

        expected_seq: fail with SeqConflict unless the log head equals it (None appends at head).
        writer: fail with LeaseLost unless this worker holds an unexpired lease on the session.
        wake: mark the session as having unprocessed input so a worker claims it.
        dedupe_key: if the session already has an append with this key, store nothing and
            return the events of that earlier append (makes client retries safe).
        """
        ...

    async def read(
        self, session_id: str, *, after_seq: int = 0, limit: int | None = None
    ) -> list[Event]: ...

    async def claim(self, worker_id: str, *, lease_s: float, limit: int = 1) -> list[str]:
        """Lease up to `limit` sessions that have unprocessed input and no live lease, the
        longest waiting first.

        A store opened with a cap on the sessions one tenant may have leased at once never
        goes over it: a session of a tenant at its cap stays queued until one of that
        tenant's leases is given back or runs out, and sessions of other tenants are leased
        past it.
        """
        ...

    async def heartbeat(self, session_id: str, worker_id: str, *, lease_s: float) -> bool:
        """Extend the lease. False means it was lost."""
        ...

    async def release(
        self, session_id: str, worker_id: str, *, seen_seq: int, waiting: bool = False
    ) -> None:
        """Give the lease back. The session stays queued if its head moved past `seen_seq`,
        so input that arrived while the worker was finishing is never lost."""
        ...

    async def count_active(self, tenant_id: str) -> int:
        """Sessions of this tenant that are queued or running."""
        ...

    async def read_usage(self, tenant_id: str, *, since: date, until: date) -> TenantUsage:
        """What the tenant used from one day to another, both included. Days are in UTC. It is
        counted as events are stored, so it costs the days asked for and not the logs, and a
        session that is deleted leaves its part."""
        ...

    # What the admin page reads. Each is a fixed number of statements, however many tenants
    # there are, and `today` and the other days are days in UTC.

    async def count_tenants(self, today: date) -> TenantCounts: ...
    async def count_active_tenants(self, today: date) -> ActiveTenants: ...
    async def read_live_sessions(self, *, limit: int) -> LiveSessions:
        """Count the sessions, and list at most `limit` of those queued or running, the one
        that has gone longest without a change first."""
        ...

    async def read_days(
        self, *, since: date, until: date, tenant_id: str | None = None
    ) -> dict[date, DayUsage]:
        """What all tenants, or one, used on each day from `since` to `until`, both included.
        A day on which nothing was counted is not in the answer."""
        ...

    async def count_new_tenants(self, *, since: date, until: date) -> dict[date, int]:
        """How many of the tenants there are now were created on each day from `since` to
        `until`, both included. A day without one is not in the answer."""
        ...

    async def read_tenant_stats(self, *, today: date, tenant_id: str) -> TenantStats | None:
        """The tenant with what it keeps and uses; None when there is no such tenant."""
        ...

    async def page_tenant_stats(
        self,
        *,
        today: date,
        search: str,
        sort: TenantSort,
        descending: bool,
        after: TenantPlace | None,
        limit: int,
    ) -> TenantPage:
        """At most `limit` tenants with what each keeps and uses, in the order of
        `tenant_place`, reversed when `descending`, from the first past `after` in that order.
        Only those whose casefolded name or `emails.compared` email holds `search`, which is
        given casefolded. Reads the page, and of the other tenants what they are sorted by."""
        ...

    # Signing in to the admin page. Codes and session tokens are secrets like API keys: only
    # their hashes are stored. Neither is an API key, and no API key is one of them.

    async def create_admin_code(self, email: str, *, ttl_s: float) -> tuple[str, datetime]:
        """A new code that signs `email` in once within `ttl_s` seconds, and until when."""
        ...

    async def redeem_admin_code(
        self, code: str, *, emails: Sequence[str], session_s: float
    ) -> tuple[AdminSession, str] | None:
        """Use up the code and start a session for its address that lasts `session_s`
        seconds: the session and its token. None when the code is unknown, used or expired, or
        its address is not one of `emails`. Of callers that bring one code at the same moment,
        one gets the session."""
        ...

    async def get_admin_session(self, token: str) -> AdminSession | None:
        """The session with this token, while it has not expired."""
        ...

    async def delete_admin_session(self, token: str) -> None: ...
    async def list_admin_sessions(self) -> list[AdminSession]:
        """The sessions that have not expired, oldest first."""
        ...

    async def delete_admin_signins(self, email: str) -> tuple[int, int]:
        """End the sessions of this address and its unused codes. Returns how many of each
        had not expired."""
        ...

    async def keep_admin_signins(self, emails: Sequence[str]) -> None:
        """End the sessions and codes of every address but these."""
        ...

    # Signing in through an identity provider. The state a sign-in leaves with and the token of
    # the session it starts are secrets like API keys: only their hashes are stored. A deleted
    # tenant takes its sessions with it.

    async def tenant_for_email(self, email: str, *, name: str) -> Tenant:
        """The oldest tenant whose email is `email`, compared as `emails.compared` does; the
        address is given in that form. Without one, a tenant with this name and email is made,
        and of callers that ask for it at once all get the same."""
        ...

    async def create_pending_sign_in(
        self, pending: PendingSignIn, *, browser: str, ttl_s: float
    ) -> str:
        """Keep a sign-in that leaves for the provider, for `ttl_s` seconds, and return its new
        `state`. `browser` is a secret of the browser it leaves from."""
        ...

    async def redeem_pending_sign_in(self, state: str, *, browser: str) -> PendingSignIn | None:
        """Take the sign-in with this state that left from this browser. None when there is
        none: unknown, used, expired or of another browser. A state works once."""
        ...

    async def create_browser_session(
        self, tenant_id: str, *, email: str, name: str, verified: bool, session_s: float
    ) -> tuple[BrowserSession, str]:
        """A session of the tenant that lasts `session_s` seconds, and its token. NotFound
        without such a tenant."""
        ...

    async def get_browser_session(self, token: str) -> BrowserSession | None:
        """The session with this token, while it has not expired."""
        ...

    async def delete_browser_session(self, token: str) -> None: ...
    async def list_browser_sessions(self) -> list[BrowserSession]:
        """The sessions that have not expired, oldest first."""
        ...

    async def delete_browser_sessions(
        self, *, email: str | None = None, tenant_id: str | None = None
    ) -> int:
        """End the sessions of this address and those of this tenant. Returns how many had not
        expired."""
        ...


class Bus(Protocol):
    """Live fan-out to stream readers and workers. Loss is tolerated: the log is the truth."""

    async def publish(self, session_id: str, item: BusItem) -> None: ...
    def subscribe(self, session_id: str) -> AbstractAsyncContextManager[AsyncIterator[BusItem]]: ...
    async def inflight(self, session_id: str) -> Sequence[Delta]:
        """Where the model call in progress stands, for a reader that joins late: its status
        while it waits (`queued` or `retrying`), and its output so far, merged per kind. Any
        later status of the call ends the wait, and `done` ends the call."""
        ...

    async def notify_work(self) -> None: ...
    async def wait_work(self, timeout_s: float) -> None:
        """Return when notify_work was called (by any process) or after the timeout."""
        ...

    async def close(self) -> None: ...


# ---------------------------------------------------------------------------- model layer


class Capabilities(Frozen):
    backend: Literal["llamacpp", "ollama", "vllm", "openai", "unknown"] = "unknown"
    context_window: int = 8192  # tokens one request may use, prompt plus output
    json_schema: bool = False  # enforces `response_format` of type json_schema while decoding
    slots: int | None = None
    slot_pinning: bool = False  # honours a slot id per request


class ChatMessage(Frozen):
    role: Literal["system", "user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    tool_call_id: str | None = None


class ModelRequest(Frozen):
    model: str
    messages: tuple[ChatMessage, ...]
    tools: tuple[ToolSpec, ...] = ()
    response_schema: dict[str, JsonValue] | None = None
    temperature: float = 0.2
    seed: int | None = None
    max_tokens: int = 1024
    slot_id: int | None = None


class RawToolCall(Frozen):
    call_id: str
    name: str
    arguments: str  # exactly what the model produced, possibly not valid JSON


class ModelResult(Frozen):
    text: str = ""
    reasoning: str = ""
    tool_calls: tuple[RawToolCall, ...] = ()
    finish_reason: FinishReason = "stop"
    usage: Usage = Usage()
    ttft_ms: float | None = None
    total_ms: float = 0


DeltaKind = Literal["text", "reasoning"]
DeltaSink = Callable[[DeltaKind, str], Awaitable[None]]


class ModelClient(Protocol):
    async def capabilities(self) -> Capabilities:
        """Probe the server once and cache the answer."""
        ...

    async def check(self) -> None:
        """Ask the server now whether it is up, without a completion, and raise ModelError when
        it is not. Unlike `capabilities` this never answers from memory."""
        ...

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        """Run one completion, streaming pieces to `on_delta`. Cancelling the awaiting task
        must close the HTTP stream so the server stops generating."""
        ...

    async def close(self) -> None: ...


class ModelRegistry(Protocol):
    def get(self, name: str) -> tuple[EndpointConfig, ModelClient]:
        """Raise NotFound for an unknown endpoint name."""
        ...

    def names(self) -> list[str]: ...
    async def close(self) -> None: ...


# ---------------------------------------------------------------------------- transcript and steps

# How the `json` protocol shows tool outcomes and harness notes to the model: as user messages
# that start with these words.
TOOL_RESULT_PREFIX = "Tool result"
HARNESS_PREFIX = "[harness]"
# Comes before what the user says where that is joined to text of another origin.
USER_SAYS = f"{HARNESS_PREFIX} The user says:"


class UserTurn(Frozen):
    kind: Literal["user"] = "user"
    message_id: str
    text: str


class AssistantStep(Frozen):
    kind: Literal["assistant"] = "assistant"
    call_id: str
    text: str = ""
    reasoning: str = ""
    calls: tuple[ToolCall, ...] = ()


class ToolOutcome(Frozen):
    kind: Literal["tool"] = "tool"
    call_id: str
    name: str
    ok: bool
    output: str
    elided: bool = False


class HarnessNote(Frozen):
    kind: Literal["note"] = "note"
    text: str


class Summary(Frozen):
    kind: Literal["summary"] = "summary"
    text: str


TranscriptItem = UserTurn | AssistantStep | ToolOutcome | HarnessNote | Summary
RefTable = Mapping[str, tuple[str, ...]]  # reference kind -> values, oldest first
# Asks the environment whether a reference exists now: (kind, value) -> bool.
ExistenceCheck = Callable[[str, str], Awaitable[bool]]


class PreparedStep(Frozen):
    """A model request ready to send, with the facts the log records about it."""

    request: ModelRequest
    protocol: ActionProtocol
    enforced: bool
    system_digest: str
    tools_digest: str
    messages_digest: str
    est_prompt_tokens: int
    grounded_params: int = 0


class Step(Frozen):
    """What the model did in one call, already parsed, repaired and validated."""

    text: str = ""
    reasoning: str = ""
    calls: tuple[ProposedCall, ...] = ()
    finish_reason: FinishReason = "stop"
    usage: Usage = Usage()
    ttft_ms: float | None = None
    total_ms: float = 0
    raw: str | None = None
    parse_error: ErrorInfo | None = None


class StepRunner(Protocol):
    """Turns a transcript into a model request and the model's output into a Step.

    This is where the action protocol (native tool calls or a schema-constrained JSON action),
    repair and grounding live. The engine never looks at raw model output.
    """

    def prepare(
        self,
        *,
        endpoint: EndpointConfig,
        capabilities: Capabilities,
        config: SessionConfig,
        transcript: Sequence[TranscriptItem],
        tools: Sequence[ToolSpec],
        refs: RefTable,
        chars_per_token: float,
        final_only: bool = False,
        delegated: bool = False,
    ) -> PreparedStep:
        """Pure and deterministic: the same inputs give the same request and digests.

        `tools` are the session's tools. With `final_only` the step may use none of them and
        has to answer: the request is built so that a tool call cannot be made, and
        `tools_digest` is that of no tools. With `delegated` the step is a sub-agent's, which
        cannot delegate: where the schema is enforced it leaves `delegate` out, and nothing
        else differs, so the sub-agent shares the cached prefix."""
        ...

    async def execute(
        self,
        prepared: PreparedStep,
        client: ModelClient,
        *,
        config: SessionConfig,
        tools: Sequence[ToolSpec],
        refs: RefTable,
        slot_id: int | None,
        new_call_id: Callable[[], str],
        on_delta: DeltaSink | None = None,
        exists: ExistenceCheck | None = None,
        final_only: bool = False,
    ) -> Step:
        """Call the model. Model-side faults raise; unusable output comes back as a Step with
        `parse_error` or with calls marked `invalid`, never as an exception.

        `tools` and `final_only` are what the request was prepared with. In a `final_only`
        step every call the model still writes comes back `invalid`.

        `exists` lets grounding accept a reference the table does not hold but the environment
        does. Without it, only the table counts."""
        ...


# ---------------------------------------------------------------------------- sandbox and tools

# The harness's own directory in a workspace, where it saves long tool outputs. The model may
# read what is in it and may never write to it.
HARNESS_DIR = ".singletree"
# The tool that hands a part of the task to a sub-agent. The engine carries it out itself: the
# sub-agent's conversation is part of the session's log, and its answer is the tool's result.
DELEGATE_TOOL = "delegate"


class ExecResult(Frozen):
    exit_code: int | None  # None when the command was killed
    stdout: str
    stderr: str
    timed_out: bool = False
    truncated: bool = False
    duration_ms: float = 0


class DirEntry(Frozen):
    path: str  # relative to the workspace root, POSIX separators
    is_dir: bool
    size: int = 0


class FileChange(Frozen):
    path: str
    change: Literal["added", "modified", "deleted"]


class Sandbox(Protocol):
    """One session's isolated workspace. Paths are relative to its root; escapes are refused."""

    async def exec(
        self, command: str, *, timeout_s: float, max_output_chars: int = 65_536
    ) -> ExecResult: ...

    async def read_file(self, path: str, *, max_bytes: int = 1_000_000) -> bytes: ...
    async def write_file(self, path: str, data: bytes) -> None: ...
    async def stat(self, path: str) -> DirEntry | None: ...
    async def walk(self, path: str = ".", *, max_entries: int = 2000) -> list[DirEntry]:
        """Everything under `path`, skipping `.git` and `node_modules` contents."""
        ...


class SandboxProvider(Protocol):
    async def selftest(self) -> None:
        """Raise if this driver cannot isolate commands on this host. Called at startup so the
        server refuses to run instead of running commands unsandboxed."""
        ...

    async def get(self, session_id: str, tenant_id: str) -> Sandbox:
        """Create the session's sandbox on first use, then return the same one."""
        ...

    async def snapshot(self, session_id: str) -> str | None:
        """Record the workspace's files. None when the workspace is over the size limit."""
        ...

    async def diff(self, session_id: str, older: str | None, newer: str) -> list[FileChange]: ...
    async def read_snapshot_file(
        self, session_id: str, snapshot_id: str, path: str, *, max_bytes: int | None = None
    ) -> bytes:
        """The content a file had in a snapshot, or only its first `max_bytes` bytes."""
        ...

    async def clone(
        self, source_session_id: str, snapshot_id: str | None, session_id: str, tenant_id: str
    ) -> None:
        """Create a new session's workspace from a snapshot of another (empty when None)."""
        ...

    async def destroy(self, session_id: str) -> None: ...
    async def running(self) -> int:
        """How many sandboxes run now, asked of what runs them. Raise SandboxUnavailable when
        that does not answer."""
        ...

    async def close(self) -> None: ...


@dataclass(frozen=True, slots=True)
class ToolContext:
    call_id: str
    sandbox: Sandbox
    budgets: Budgets
    session_id: str
    tenant_id: str
    answer: str = ""  # for `delegate` alone: what its sub-agent answered
    features: Features = field(default_factory=Features)  # the session's, for the file tools


class ToolOutput(Frozen):
    ok: bool
    output: str
    error: ErrorInfo | None = None
    refs: tuple[Ref, ...] = ()
    truncated: bool = False  # `output` is the head and tail of a longer text
    full_output_path: str | None = None  # workspace file holding the uncut output


class Tool(Protocol):
    spec: ToolSpec

    async def run(self, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        """Never raises for a failure the model could act on; returns ok=False instead."""
        ...


class ToolRegistry(Protocol):
    """The tools a server has of its own. The built-in ones go to every session as they are.
    What else a session is offered can change with the server, so it is recorded in the
    session's log, and a run is offered what its log says."""

    def get(self, name: str) -> Tool | None: ...
    def specs(self, config: SessionConfig) -> list[ToolSpec]:
        """The built-in tools a session with this configuration is given, in a stable order (it
        is part of the prompt, and so of the prefix cache)."""
        ...

    def added(self, config: SessionConfig) -> list[ToolSpec]:
        """The tools beyond those that this server offers such a session now, in a stable
        order."""
        ...

    def writes_workspace(self, name: str, offered: Set[str]) -> bool:
        """Whether a call of the tool with this name can have changed the workspace. Only the
        mutating ones of the built-in tools do. No added tool does, and none that the session's
        log records as offered (`offered`), wherever it comes from. A name nobody knows is taken
        to: nothing says what such a call did."""
        ...


class ToolSource(Protocol):
    """Tools from outside the registry, such as those of MCP servers. What a session is offered
    of them is recorded with the registry's added tools, and a tool is made from the recorded
    spec."""

    async def offer(self, config: SessionConfig) -> ToolsOffered:
        """What a session with this configuration is offered of them now."""
        ...

    def tool(self, spec: ToolSpec) -> Tool: ...

    async def end_session(self, session_id: str) -> None:
        """Close what is held for this session only."""
        ...


# ---------------------------------------------------------------------------- scheduling


class SlotLease(Frozen):
    slot_id: int | None  # None when the server has no addressable slots
    queue_ms: float


# Told that a call has to wait for a slot: how many calls were already waiting for the endpoint.
QueueNotice = Callable[[int], Awaitable[None]]


class InferenceScheduler(Protocol):
    def lease(
        self,
        *,
        endpoint: str,
        session_id: str,
        tenant_id: str,
        on_queued: QueueNotice | None = None,
    ) -> AbstractAsyncContextManager[SlotLease]:
        """Wait for a slot on the endpoint, fairly across tenants, preferring the slot this
        session used last. Raises QueueFull when too many calls are already waiting, and
        ModelError when a call that held a slot ended with one that says the server is hung.

        `on_queued` is called once, and only for a call that finds no slot free and joins the
        queue. The slot can be granted while it runs."""
        ...

    def stats(self) -> dict[str, JsonValue]: ...


DriveOutcome = Literal["idle", "waiting", "lost_lease"]


class DriveResult(Frozen):
    outcome: DriveOutcome
    seen_seq: int  # the last log position the driver took into account


class SessionDriver(Protocol):
    async def drive(self, session_id: str, *, worker_id: str) -> DriveResult:
        """Advance one leased session until it has nothing left to do, needs a human, or the
        lease is lost. Safe to call again after a crash at any point. The caller owns the
        lease: it heartbeats while this runs and releases with `seen_seq` afterwards."""
        ...


# The notes a new session of a tenant is shown.
NoteSource = Callable[[str], Awaitable[Sequence[ShownNote]]]


@dataclass(frozen=True, slots=True)
class EngineDeps:
    store: EventStore
    bus: Bus
    models: ModelRegistry
    scheduler: InferenceScheduler
    sandboxes: SandboxProvider
    tools: ToolRegistry
    steps: StepRunner
    new_id: Callable[[str], str]
    now: Callable[[], datetime]
    monotonic: Callable[[], float]
    source: ToolSource
    metrics: Metrics = field(default_factory=Metrics)
    notes: NoteSource | None = None  # None where the server keeps no notes

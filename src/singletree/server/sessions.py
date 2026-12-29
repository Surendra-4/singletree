"""Session routes: create, list, read, rename, delete, and the input a user sends to a run."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Query

from singletree import deletion
from singletree.events import ApprovalResolved, CancelRequested, UserMessage
from singletree.ids import new_id
from singletree.protocols import EventStore, FamilyMember, SeqConflict, SessionRecord
from singletree.server.appends import Input, announce, append_decided
from singletree.server.bounds import bounded_checks
from singletree.server.errors import ApiError, not_found, retry_after
from singletree.server.history import pending_calls, state_at
from singletree.server.quota import quota_refusal
from singletree.server.schemas import (
    Accepted,
    CreateSession,
    EventPage,
    FamilySession,
    MessageAccepted,
    PostMessage,
    RenameSession,
    ResolveApproval,
    SessionFamily,
    SessionList,
)
from singletree.server.sessionconfig import complete_config
from singletree.server.state import (
    API_PREFIX,
    Auth,
    Owned,
    State,
    require_session,
    require_session_room,
)

router = APIRouter(prefix=API_PREFIX)

# A tenant at its cap gets a slot back when one of its runs ends, which no clock predicts; this
# is how long a client should wait before it looks again.
_ACTIVE_CAP_RETRY_S = 5.0

MAX_FAMILY_SESSIONS = 200  # in one answer


@router.post("/sessions", status_code=201)
async def create_session(
    state: State, who: Auth, body: Annotated[CreateSession | None, Body()] = None
) -> SessionRecord:
    request = body or CreateSession()
    await require_session_room(state, who.tenant_id)
    config = await complete_config(state.runtime, request.config)
    record = await state.runtime.store.create_session(who.tenant_id, config, title=request.title)
    state.metrics.sessions_created.inc()
    return record


@router.get("/sessions")
async def list_sessions(
    state: State,
    who: Auth,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: str | None = None,
) -> SessionList:
    page = await state.runtime.store.list_sessions(who.tenant_id, limit=limit + 1, before=before)
    sessions = page[:limit]
    return SessionList(
        sessions=tuple(sessions), next_before=sessions[-1].id if len(page) > limit else None
    )


@router.get("/sessions/{session_id}")
async def get_session(session: Owned) -> SessionRecord:
    return session


@router.get("/sessions/{session_id}/family")
async def read_family(session: Owned, state: State) -> SessionFamily:
    """The session, those it was forked from and those forked from them, as one tree.

    In a family of more than MAX_FAMILY_SESSIONS the answer holds those nearest to the root,
    and the session that was asked about may not be one of them."""
    family = await state.runtime.store.list_family(
        session.tenant_id, session.id, limit=MAX_FAMILY_SESSIONS + 1
    )
    if not family:  # deleted since it was looked up
        raise not_found(f"session {session.id}")
    root_id = family[0].session.id
    return SessionFamily(
        root_id=root_id,
        truncated=len(family) > MAX_FAMILY_SESSIONS,
        sessions=tuple(_in_family(root_id, member) for member in family[:MAX_FAMILY_SESSIONS]),
    )


def _in_family(root_id: str, member: FamilyMember) -> FamilySession:
    record = member.session
    return FamilySession(
        id=record.id,
        # The record of a fork whose parent was deleted still names it. Here it would name a
        # session that is not in the list, and leave a reader looking for the root.
        parent_id=None if record.id == root_id else record.parent_id,
        forked_at_seq=record.forked_at_seq,
        title=record.title,
        created_at=record.created_at,
        updated_at=record.updated_at,
        status=record.status,
        head_seq=record.head_seq,
        first_message=member.first_message,
        first_message_seq=member.first_message_seq,
        first_run=member.first_run,
        left_run=member.left_run,
    )


@router.patch("/sessions/{session_id}")
async def rename_session(body: RenameSession, session: Owned, state: State) -> SessionRecord:
    await state.runtime.store.set_title(session.id, body.title)
    return await require_session(state.runtime.store, session.id, session.tenant_id)


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_session(session: Owned, state: State) -> None:
    await deletion.delete_session(state.runtime.store, state.runtime.sandboxes, session.id)
    await state.runtime.mcp.end_session(session.id)


@router.post("/sessions/{session_id}/messages", status_code=202)
async def post_message(body: PostMessage, session: Owned, state: State) -> MessageAccepted:
    """The refusals come cheapest first, and those that are final for this request before the
    ones that pass by themselves, the longest first: what is wrong with the message (its size,
    its checks), the session's event limit, what the tenant may use in a day, and its cap on
    working sessions."""
    store, limits = state.runtime.store, state.runtime.config.limits
    if len(body.text) > limits.max_message_chars:
        raise ApiError(
            413,
            "message_too_large",
            f"the message has {len(body.text)} characters; the limit is {limits.max_message_chars}",
        )
    checks = bounded_checks(body.checks, limits)
    message_id = body.message_id or new_id("msg")
    message = UserMessage(
        message_id=message_id, text=body.text, delivery=body.delivery, checks=checks
    )
    if session.head_seq >= limits.max_session_events:
        # Whatever the delivery mode. A run in progress may still finish: its own budget
        # bounds what it adds.
        full = ApiError(
            409,
            "session_full",
            f"the session has reached its event limit of {limits.max_session_events}; "
            "start a new session",
        )
        return await _repeated_or_refused(store, session, message, full)
    refusal = await quota_refusal(state, session.tenant_id)
    if refusal is not None:
        return await _repeated_or_refused(store, session, message, refusal)
    starts_work = session.status not in ("queued", "running")
    if starts_work and (
        await store.count_active(session.tenant_id) >= limits.max_active_sessions_per_tenant
    ):
        raise ApiError(
            429,
            "too_many_active_sessions",
            f"{limits.max_active_sessions_per_tenant} sessions are already working; "
            "wait for one to finish",
            headers=retry_after(_ACTIVE_CAP_RETRY_S),
        )
    stored = await store.append(session.id, [message], wake=True, dedupe_key=message_id)
    seq = stored[-1].seq
    await announce(state.runtime, session.id, seq)
    state.metrics.messages_posted.inc()
    return MessageAccepted(message_id=message_id, seq=seq)


async def _repeated_or_refused(
    store: EventStore, session: SessionRecord, message: UserMessage, refusal: ApiError
) -> MessageAccepted:
    """The answer once a limit is reached. A client that repeats a message the log already
    holds (its first answer was lost on the way, say) gets that answer again: the message id is
    an idempotency key whatever has happened since. Any other message is refused.

    The store tells the two apart in one step. It looks for an earlier append with the key
    before it compares heads, and no log has head 0: this append can only be a repeat."""
    try:
        stored = await store.append(
            session.id, [message], expected_seq=0, dedupe_key=message.message_id
        )
    except SeqConflict:
        raise refusal from None
    return MessageAccepted(message_id=message.message_id, seq=stored[-1].seq)


@router.get("/sessions/{session_id}/events")
async def read_events(
    session: Owned,
    state: State,
    after: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> EventPage:
    events = await state.runtime.store.read(session.id, after_seq=after, limit=limit)
    head_seq = max(session.head_seq, events[-1].seq) if events else session.head_seq
    return EventPage(events=tuple(events), head_seq=head_seq)


@router.post("/sessions/{session_id}/approvals", status_code=202)
async def resolve_approval(body: ResolveApproval, session: Owned, state: State) -> Accepted:
    store = state.runtime.store

    async def decide(head_seq: int) -> Input:
        calls = await pending_calls(store, session.id, head_seq)
        waiting = calls is not None and any(
            pending.call.call_id == body.call_id
            and pending.approval_requested
            and pending.resolution is None
            for pending in calls
        )
        if not waiting:
            raise ApiError(409, "not_pending", f"call {body.call_id} is not waiting for approval")
        return Input(
            ApprovalResolved(
                call_id=body.call_id, decision=body.decision, scope=body.scope, note=body.note
            )
        )

    return Accepted(seq=await append_decided(state.runtime, session, decide))


@router.post("/sessions/{session_id}/cancel", status_code=202)
async def cancel(session: Owned, state: State) -> Accepted:
    """Cancelling a session that has nothing in progress appends nothing: a stray
    `cancel.requested` must not be left in the log to meet the next run.

    Whether a run is open shows at the end of the log. Only when none is does the whole log
    have to be read, for a message that no run has picked up. A cancel with no run to stop
    is recorded and wakes nobody: a worker could do nothing with it but start that message,
    and a cancel must never be what starts work (an imported session can hold such a message
    without ever having been woken)."""
    store = state.runtime.store

    async def decide(head_seq: int) -> Input | None:
        if await pending_calls(store, session.id, head_seq) is not None:
            return Input(CancelRequested())
        queued = (await state_at(store, session.id, head_seq)).queued
        return Input(CancelRequested(), wake=False) if queued else None

    return Accepted(seq=await append_decided(state.runtime, session, decide))

"""Sessions that start from an existing log: fork, export and import."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from singletree.config import Limits
from singletree.deletion import delete_session
from singletree.events import CancelRequested, Event, EventData, SessionConfig, SessionCreated
from singletree.offloop import off_loop
from singletree.protocols import EventStore, SessionRecord
from singletree.runtime import Runtime
from singletree.server.appends import announce
from singletree.server.bounds import refuse_log_over
from singletree.server.errors import ApiError, describe_validation, invalid
from singletree.server.history import fork_point, read_after
from singletree.server.schemas import Fork
from singletree.server.state import (
    API_PREFIX,
    Auth,
    Owned,
    State,
    require_session,
    require_session_room,
)
from singletree.state import fold

router = APIRouter(prefix=API_PREFIX)

IMPORT_PATH = API_PREFIX + "/sessions/import"
MAX_IMPORT_BYTES = 32 * 1024 * 1024
# A page of another site can make a browser post a body here without asking first, but only
# with no content type or one of three form types. Asking for one of these makes the browser
# ask first, which matters when `auth = "none"` and the request needs no key.
IMPORT_MEDIA_TYPES = ("application/x-ndjson", "application/json")


@router.post("/sessions/{session_id}/fork", status_code=201)
async def fork_session(body: Fork, session: Owned, state: State) -> SessionRecord:
    """Start a new session from the first `at_seq` events, with the workspace as it was then.

    `fork_point` states which record of the workspace that is. The workspace is empty when
    nothing had changed it yet, and the fork is one event longer than asked when `at_seq`
    names the result of a command whose record is the next event. Where the log holds no
    record of the files at that point, the fork is refused: its files would be older than
    its log says, and nothing would show it.
    """
    runtime = state.runtime
    if body.at_seq > session.head_seq:
        raise invalid(f"at_seq: the log ends at {session.head_seq}")
    await require_session_room(state, session.tenant_id)
    following = read_after(runtime.store, session.id, upto_seq=body.at_seq + 1)
    log = [event async for event in following]
    run = (await off_loop(body.at_seq, lambda: fold(log[: body.at_seq]))).run
    if run is not None and run.sub is not None:
        raise ApiError(
            409,
            "inside_delegation",
            "that point is in the middle of a sub-agent's work; fork from before the "
            "delegation or from after it has finished",
        )
    point = fork_point(log, body.at_seq, runtime.tools)
    if point is None:
        raise _not_recorded(
            "a command had changed, or was changing, the workspace at that point and it was "
            "not recorded there"
        )
    recorded = point.recorded
    if recorded is not None and recorded.snapshot_id is None:
        why = "was too large to record" if recorded.reason == "too_large" else "failed to record"
        raise _not_recorded(f"the workspace {why} at that point")
    prefix = log[: point.seq]
    child = await runtime.store.create_session(
        session.tenant_id,
        session.config,
        title=session.title,
        parent_id=session.id,
        forked_at_seq=point.seq,
        events=[event.data for event in prefix[1:]],
    )
    try:
        await runtime.sandboxes.clone(
            session.id, recorded.snapshot_id if recorded else None, child.id, session.tenant_id
        )
        await require_session(runtime.store, child.id, child.tenant_id)
    except BaseException:
        # Also when somebody deleted it meanwhile: that came too early for these files.
        await delete_session(runtime.store, runtime.sandboxes, child.id)
        raise
    state.metrics.sessions_created.inc()
    # The copy ends inside a run exactly when the log up to `at_seq` does: a record ends none.
    return child if run is None else await _settled(runtime, child)


@router.get("/sessions/{session_id}/export")
async def export_session(session: Owned, state: State) -> StreamingResponse:
    return StreamingResponse(
        export_lines(state.runtime.store, session.id),
        media_type="application/x-ndjson",
        headers={"Content-Disposition": f'attachment; filename="{session.id}.jsonl"'},
    )


@router.post("/sessions/import", status_code=201)
async def import_session(request: Request, state: State, who: Auth) -> SessionRecord:
    """Create a session from an exported log. It is a new root: the exported session's id and
    its parent are not kept, since neither needs to exist here. Its workspace starts empty.

    An import never starts work. Whatever the log holds (a message no run has picked up, with
    its completion checks; a run that was cut off), the session is created without waking a
    worker and is `idle`. The next message its owner posts wakes it, and the engine goes on
    from the log as it is."""
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type not in IMPORT_MEDIA_TYPES:
        raise ApiError(
            415,
            "unsupported_media_type",
            f"send the log with Content-Type: {IMPORT_MEDIA_TYPES[0]}",
        )
    # What is wrong with the log itself comes first, cheapest first: its length, then its
    # form, then settings over this server's bounds. Then whether the tenant has room for it.
    limits = state.runtime.config.limits
    config, events = await asyncio.to_thread(_imported, await request.body(), limits)
    await require_session_room(state, who.tenant_id)
    record = await state.runtime.store.create_session(who.tenant_id, config, events=events)
    state.metrics.sessions_created.inc()
    return record


async def export_lines(store: EventStore, session_id: str) -> AsyncIterator[str]:
    """The session's log as JSON lines, one event per line."""
    async for event in read_after(store, session_id):
        yield event.model_dump_json() + "\n"


def parse_export(body: bytes, *, max_events: int) -> tuple[SessionConfig, list[Event]]:
    """Validate an exported log and return its session config and the events after
    `session.created`. Events must be numbered from 1 without a gap. A log of more than
    `max_events` events is refused before any of them is parsed."""
    lines = [(number, line) for number, line in enumerate(body.splitlines(), 1) if line.strip()]
    if len(lines) > max_events:
        raise ApiError(
            413,
            "too_many_events",
            f"the log has {len(lines)} events; a session holds at most {max_events}",
        )
    config: SessionConfig | None = None
    events: list[Event] = []
    for number, line in lines:
        try:
            event = Event.model_validate_json(line)
        except ValidationError as error:
            raise invalid(describe_validation(error, prefix=f"line {number}")) from error
        seq = len(events) + (1 if config is None else 2)
        if event.seq != seq:
            raise invalid(f"line {number}: expected seq {seq}, found {event.seq}")
        if isinstance(event.data, SessionCreated) != (config is None):
            raise invalid(f"line {number}: session.created opens a log, and only opens it")
        if isinstance(event.data, SessionCreated):
            config = event.data.config
        else:
            events.append(event)
    if config is None:
        raise invalid("the body holds no events")
    return config, events


def _not_recorded(what_happened: str) -> ApiError:
    return ApiError(
        409,
        "workspace_not_recorded",
        f"{what_happened}, so a fork from it could not have its files; fork from a point "
        "where the workspace was recorded",
    )


def _imported(body: bytes, limits: Limits) -> tuple[SessionConfig, list[EventData]]:
    """What an import stores after `session.created`: the events of the log and, when the log
    stops inside a run, a request to cancel it. Nothing here was carrying that run out, and
    its workspace is not here either, so the engine closes it before anything else once the
    session is woken. Parsing and folding a long log takes long: this runs on a thread."""
    config, log = parse_export(body, max_events=limits.max_session_events)
    refuse_log_over(config, log, limits)
    events: list[EventData] = [event.data for event in log]
    if fold(log).run is not None:
        events.append(CancelRequested(reason="import"))
    return config, events


async def _settled(runtime: Runtime, record: SessionRecord) -> SessionRecord:
    """A fork's log can stop in the middle of a run that nothing here is carrying out. Ask the
    engine to close it, so the new session starts from a finished state. Like all work, that
    waits its turn under the tenant's cap on working sessions."""
    stored = await runtime.store.append(record.id, [CancelRequested(reason="fork")], wake=True)
    await announce(runtime, record.id, stored[-1].seq)
    return await require_session(runtime.store, record.id, record.tenant_id)

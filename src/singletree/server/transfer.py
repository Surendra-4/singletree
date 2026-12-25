"""Sessions that start from an existing log: fork, export and import."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from singletree.events import CancelRequested, Event, SessionConfig, SessionCreated
from singletree.protocols import EventStore, SessionRecord
from singletree.runtime import Runtime
from singletree.server.appends import announce
from singletree.server.errors import describe_validation, invalid
from singletree.server.history import has_open_run, snapshot_ids
from singletree.server.schemas import Fork
from singletree.server.state import API_PREFIX, Auth, Owned, State, require_session

router = APIRouter(prefix=API_PREFIX)

IMPORT_PATH = API_PREFIX + "/sessions/import"
MAX_IMPORT_BYTES = 32 * 1024 * 1024
_PAGE = 500


@router.post("/sessions/{session_id}/fork", status_code=201)
async def fork_session(body: Fork, session: Owned, state: State) -> SessionRecord:
    """Start a new session from the first `at_seq` events, with the workspace as it was then."""
    runtime = state.runtime
    if body.at_seq > session.head_seq:
        raise invalid(f"at_seq: the log ends at {session.head_seq}")
    prefix = await runtime.store.read(session.id, limit=body.at_seq)
    snapshots = snapshot_ids(prefix)
    child = await runtime.store.create_session(
        session.tenant_id,
        session.config,
        title=session.title,
        parent_id=session.id,
        forked_at_seq=body.at_seq,
        events=[event.data for event in prefix[1:]],
    )
    try:
        await runtime.sandboxes.clone(
            session.id, snapshots[-1] if snapshots else None, child.id, session.tenant_id
        )
    except BaseException:
        await runtime.store.delete_session(child.id)
        raise
    state.metrics.sessions_created.inc()
    return await _settled(runtime, child, prefix, reason="fork")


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
    its parent are not kept, since neither needs to exist here. Its workspace starts empty."""
    config, events = await asyncio.to_thread(parse_export, await request.body())
    record = await state.runtime.store.create_session(
        who.tenant_id, config, events=[event.data for event in events]
    )
    state.metrics.sessions_created.inc()
    return await _settled(state.runtime, record, events, reason="import")


async def export_lines(store: EventStore, session_id: str) -> AsyncIterator[str]:
    """The session's log as JSON lines, one event per line, read a page at a time."""
    cursor = 0
    while True:
        page = await store.read(session_id, after_seq=cursor, limit=_PAGE)
        for event in page:
            yield event.model_dump_json() + "\n"
        if len(page) < _PAGE:
            return
        cursor = page[-1].seq


def parse_export(body: bytes) -> tuple[SessionConfig, list[Event]]:
    """Validate an exported log and return its session config and the events after
    `session.created`. Events must be numbered from 1 without a gap."""
    config: SessionConfig | None = None
    events: list[Event] = []
    for number, line in enumerate(body.splitlines(), start=1):
        if not line.strip():
            continue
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


async def _settled(
    runtime: Runtime, record: SessionRecord, log: Sequence[Event], *, reason: str
) -> SessionRecord:
    """A copied log can stop in the middle of a run that nothing here is carrying out. Ask the
    engine to close it, so the new session starts from a finished state."""
    if not has_open_run(log):
        return record
    stored = await runtime.store.append(record.id, [CancelRequested(reason=reason)], wake=True)
    await announce(runtime, record.id, stored[-1].seq)
    return await require_session(runtime.store, record.id, record.tenant_id)

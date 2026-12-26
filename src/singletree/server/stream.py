"""The session event stream (server-sent events).

Durable events carry their seq as the SSE id, so a client that reconnects with `Last-Event-ID`
resumes exactly after the last one it saw. Deltas carry no id: they are live output that the
next durable event supersedes.

A stream outlives the request that opened it, so the right to read is looked up again while
it is open: a key revoked in the meantime ends its streams within one keepalive interval.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import math
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from singletree.events import BusItem, Delta, Event, ModelCompleted, ModelFailed
from singletree.protocols import NotFound, Overloaded
from singletree.runtime import Runtime
from singletree.server.errors import ApiError, error_body, invalid, retry_after
from singletree.server.history import read_after
from singletree.server.state import (
    API_PREFIX,
    AppState,
    Owned,
    State,
    resolve_caller,
    unauthorized,
)

router = APIRouter(prefix=API_PREFIX)

PING_INTERVAL_S = 15.0
_PING_FRAME = b": ping\n\n"
# A tenant at its stream limit gets a place when one of its streams closes, which no clock
# predicts; this is how long a client should wait before it asks again.
_STREAM_CAP_RETRY_S = 5.0


@router.get("/sessions/{session_id}/stream")
async def stream_session(
    request: Request,
    session: Owned,
    state: State,
    after: Annotated[int, Query(ge=0)] = 0,
    last_event_id: Annotated[str | None, Header()] = None,
) -> StreamingResponse:
    """`Last-Event-ID` wins over `after`: a reconnecting client repeats its original URL, and
    the header is the newer position."""
    cursor = after if last_event_id is None else _parse_cursor(last_event_id)

    async def still_allowed() -> bool:
        return await resolve_caller(request, state) is not None

    release = _take_place(state, session.tenant_id)
    frames = session_frames(
        state.runtime, session.id, cursor, stop=state.draining, allowed=still_allowed
    )
    return _EventStream(frames, release=release)


def _take_place(state: AppState, tenant_id: str) -> Callable[[], None]:
    """Count one more open stream for the tenant, or refuse with 429 at its limit. Returns
    what gives the place back; it must be called exactly once."""
    limit = state.runtime.config.limits.max_streams_per_tenant
    if state.open_streams[tenant_id] >= limit:
        raise ApiError(
            429,
            "too_many_streams",
            f"this tenant already has {limit} event streams open; close one first",
            headers=retry_after(_STREAM_CAP_RETRY_S),
        )
    state.open_streams[tenant_id] += 1
    state.metrics.stream_connections.inc()

    def release() -> None:
        state.open_streams[tenant_id] -= 1
        if not state.open_streams[tenant_id]:
            del state.open_streams[tenant_id]
        state.metrics.stream_connections.dec()

    return release


class _EventStream(StreamingResponse):
    """The response of one stream. When it is over it closes its frames and gives its place
    back, however it ended: the client left, the server is stopping, the stream failed, or
    the client was gone before the first byte and the frames were never started."""

    def __init__(self, frames: AsyncGenerator[bytes, None], *, release: Callable[[], None]) -> None:
        super().__init__(
            frames,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )
        self._frames = frames
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()
            await self._frames.aclose()


def _parse_cursor(last_event_id: str) -> int:
    if not (last_event_id.isascii() and last_event_id.isdigit()):
        raise invalid("Last-Event-ID: must be the seq of an event")
    return int(last_event_id)


async def session_frames(
    runtime: Runtime,
    session_id: str,
    after_seq: int,
    *,
    stop: asyncio.Event,
    allowed: Callable[[], Awaitable[bool]],
    monotonic: Callable[[], float] = time.monotonic,
) -> AsyncGenerator[bytes, None]:
    """Frames for one reader: the log after `after_seq`, the output in flight, then live items.

    What is in flight is what the bus keeps for a reader who joins late: the status of a model
    call that waits, for a slot (`queued`) or for a server that failed (`retrying`), and the
    text a call has streamed so far. A reader who gets no status for an open call can take it
    that the call has its slot.

    The bus subscription opens before the log is read, so an event appended meanwhile is either
    in that read or announced on the subscription, and the cursor keeps it from being sent
    twice. The in-flight output is taken right after subscribing, not after the replay: on the
    in-process bus that makes it exactly the deltas the subscription will not deliver. On a
    bus that spans processes a delta published in between can arrive both ways; the durable
    event that ends the model call corrects it.

    The stream ends when `stop` is set, when the bus drops the subscription (the client
    reconnects and re-reads the log) or when the session is deleted. It also ends when the
    store is overloaded, after a `retry` field that says how long to stay away: every frame
    sent is whole, so the client loses nothing by coming back with the last id it saw.

    `allowed` is asked at every keepalive, and as often while output keeps the keepalive
    from coming. When it says no, the stream ends after an `error` frame with the body a
    request without a valid key gets; the client's next request is answered 401.
    """
    cursor = after_seq
    ended_calls: set[str] = set()
    asked_at = monotonic()
    async with runtime.bus.subscribe(session_id) as items:
        in_flight = await runtime.bus.inflight(session_id)
        try:
            async for event in read_after(runtime.store, session_id, cursor):
                cursor = event.seq
                if isinstance(event.data, ModelCompleted | ModelFailed):
                    ended_calls.add(event.data.call_id)
                yield _event_frame(event)
            for delta in in_flight:
                if delta.call_id not in ended_calls:
                    yield _delta_frame(delta)
            async with contextlib.aclosing(_with_pings(items, stop)) as live:
                async for item in live:
                    if item is None or monotonic() - asked_at >= PING_INTERVAL_S:
                        if not await allowed():
                            yield _error_frame(unauthorized())
                            return
                        asked_at = monotonic()
                    if item is None:
                        yield _PING_FRAME
                    elif isinstance(item, Delta):
                        yield _delta_frame(item)
                    elif item.seq > cursor:
                        async for event in read_after(runtime.store, session_id, cursor):
                            cursor = event.seq
                            yield _event_frame(event)
        except NotFound:
            return
        except Overloaded as overloaded:
            yield f"retry: {math.ceil(overloaded.retry_after_s * 1000)}\n\n".encode()


async def _with_pings(
    items: AsyncIterator[BusItem], stop: asyncio.Event
) -> AsyncGenerator[BusItem | None, None]:
    """Yield the bus items, and None (time for a ping) whenever PING_INTERVAL_S passes without
    one. Ends when the subscription does or when `stop` is set.

    One read of `items` stays pending across pings: cancelling it on a timeout would close the
    subscription's iterator.
    """
    stopped: asyncio.Future[bool] = asyncio.ensure_future(stop.wait())
    read: asyncio.Future[BusItem | None] | None = None
    try:
        while True:
            if read is None:
                read = asyncio.ensure_future(anext(items, None))
            racing: set[asyncio.Future[BusItem | None] | asyncio.Future[bool]] = {read, stopped}
            done, _ = await asyncio.wait(
                racing, timeout=PING_INTERVAL_S, return_when=asyncio.FIRST_COMPLETED
            )
            if stopped in done:
                return
            if read not in done:
                yield None
                continue
            item = read.result()
            read = None
            if item is None:
                return
            yield item
    finally:
        stopped.cancel()
        if read is not None:
            read.cancel()


def _event_frame(event: Event) -> bytes:
    return f"id: {event.seq}\nevent: event\ndata: {event.model_dump_json()}\n\n".encode()


def _error_frame(error: ApiError) -> bytes:
    return f"event: error\ndata: {json.dumps(error_body(error.kind, error.message))}\n\n".encode()


def _delta_frame(delta: Delta) -> bytes:
    """`ahead` is sent only where it says something: with the status `queued`."""
    return f"event: delta\ndata: {delta.model_dump_json(exclude_none=True)}\n\n".encode()

"""What one app instance holds, and the dependencies that give routes a caller and a session."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Annotated

from fastapi import Depends, Request
from starlette.applications import Starlette

from singletree.metrics import Metrics
from singletree.protocols import EventStore, SessionRecord
from singletree.runtime import Runtime
from singletree.server.errors import ApiError, not_found, retry_after
from singletree.server.ratelimit import RateLimiter

API_PREFIX = "/v1"
LOCAL_TENANT_NAME = "local"


@dataclass(slots=True)
class AppState:
    runtime: Runtime
    metrics: Metrics
    limiter: RateLimiter
    # Set when the process starts to shut down: event streams end instead of holding it open.
    draining: asyncio.Event = field(default_factory=asyncio.Event)
    local_tenant_id: str | None = None  # the tenant every request acts as when auth is "none"
    worker: asyncio.Task[None] | None = None


def state_of(app: Starlette) -> AppState:
    state: AppState = app.state.singletree
    return state


async def _app_state(request: Request) -> AppState:
    """A coroutine on purpose: FastAPI runs a plain function it depends on in a worker thread,
    and every request depends on this one."""
    return state_of(request.app)


State = Annotated[AppState, Depends(_app_state)]


@dataclass(frozen=True, slots=True)
class Caller:
    tenant_id: str
    key_id: str  # whose request budget this request spends


async def caller(request: Request, state: State) -> Caller:
    """Authenticate the request, then charge it to the caller's request budget."""
    who = await _authenticate(request, state)
    wait_s = state.limiter.take(who.key_id)
    if wait_s > 0:
        raise ApiError(
            429,
            "rate_limited",
            f"more than {state.runtime.config.limits.requests_per_minute} requests per minute",
            headers=retry_after(wait_s),
        )
    return who


async def _authenticate(request: Request, state: AppState) -> Caller:
    if state.local_tenant_id is not None:
        return Caller(tenant_id=state.local_tenant_id, key_id=LOCAL_TENANT_NAME)
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    secret = secret.strip()
    key = (
        await state.runtime.store.resolve_api_key(secret)
        if scheme.lower() == "bearer" and secret
        else None
    )
    if key is None:
        raise ApiError(
            401,
            "unauthorized",
            "send a valid API key as 'Authorization: Bearer <key>'",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Caller(tenant_id=key.tenant_id, key_id=key.id)


Auth = Annotated[Caller, Depends(caller)]


async def require_session(store: EventStore, session_id: str, tenant_id: str) -> SessionRecord:
    """The tenant's session. Another tenant's session is as absent as one that never existed."""
    record = await store.get_session(session_id, tenant_id=tenant_id)
    if record is None:
        raise not_found(f"session {session_id}")
    return record


async def _owned_session(session_id: str, state: State, who: Auth) -> SessionRecord:
    return await require_session(state.runtime.store, session_id, who.tenant_id)


Owned = Annotated[SessionRecord, Depends(_owned_session)]

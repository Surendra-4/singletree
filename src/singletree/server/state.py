"""What one app instance holds, and the dependencies that give routes a caller and a session."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from starlette.applications import Starlette

from singletree.metrics import Metrics
from singletree.protocols import EventStore, SessionRecord
from singletree.runtime import Runtime
from singletree.sandbox.workspaces import is_session_id
from singletree.server.adminschemas import RecentOverview
from singletree.server.errors import ApiError, not_found, retry_after
from singletree.server.ratelimit import RateLimiter
from singletree.server.readiness import Readiness

API_PREFIX = "/v1"
LOCAL_TENANT_NAME = "local"
# Requests without a valid key that one client address may send in a minute before they are
# answered 429. A key cannot be guessed, so this is not about guessing: it is what a client
# stuck on a bad key is told, and what an operator sees when someone leans on the server. A
# person who mistypes a key a few times, with a client that asks several routes at once, stays
# well under it.
FAILED_AUTH_PER_MINUTE = 30
# A tenant at its session limit gets room when it deletes a session, which no clock predicts;
# this is how long a client should wait before it asks again.
_SESSION_CAP_RETRY_S = 60.0


@dataclass(slots=True)
class AppState:
    runtime: Runtime
    metrics: Metrics
    readiness: Readiness
    limiter: RateLimiter  # requests, per key
    failed_auth: RateLimiter  # requests without a valid key or sign-in code, per client address
    started_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    recent_overview: RecentOverview = field(default_factory=RecentOverview)  # of the admin page
    # Set when the process starts to shut down: event streams end instead of holding it open.
    draining: asyncio.Event = field(default_factory=asyncio.Event)
    making_local_tenant: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Event streams this process has open, by tenant. A tenant without one has no entry.
    open_streams: Counter[str] = field(default_factory=Counter)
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
    who = await resolve_caller(request, state)
    if who is None:
        raise _not_authenticated(request, state)
    wait_s = state.limiter.take(who.key_id)
    if wait_s > 0:
        raise ApiError(
            429,
            "rate_limited",
            f"more than {state.runtime.config.limits.requests_per_minute} requests per minute",
            headers=retry_after(wait_s),
        )
    return who


async def resolve_caller(request: Request, state: AppState) -> Caller | None:
    """Whose request this is as the store sees its key now, or None without a valid key."""
    if state.runtime.config.auth == "none":
        return Caller(tenant_id=await local_tenant_id(state), key_id=LOCAL_TENANT_NAME)
    secret = bearer_secret(request)
    key = None if secret is None else await state.runtime.store.resolve_api_key(secret)
    return None if key is None else Caller(tenant_id=key.tenant_id, key_id=key.id)


def bearer_secret(request: Request) -> str | None:
    """What the request's `Authorization: Bearer` header carries, or None without one."""
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    secret = secret.strip()
    return secret if scheme.lower() == "bearer" and secret else None


def client_address(request: Request) -> str:
    return request.client.host if request.client is not None else ""


async def local_tenant_id(state: AppState) -> str:
    """The id of the one tenant of a server without keys, which is made when it is missing. Every
    request asks, as it would for a key: the operator may have deleted the tenant since. Two
    processes that both make it still agree, because the store returns the oldest of that name."""
    store = state.runtime.store
    tenant = await store.get_tenant_by_name(LOCAL_TENANT_NAME)
    if tenant is None:
        async with state.making_local_tenant:  # requests that come together make one
            tenant = await store.get_tenant_by_name(LOCAL_TENANT_NAME)
            if tenant is None:
                created = await store.create_tenant(LOCAL_TENANT_NAME)
                tenant = await store.get_tenant_by_name(LOCAL_TENANT_NAME) or created
    return tenant.id


def unauthorized() -> ApiError:
    return ApiError(
        401,
        "unauthorized",
        "send a valid API key as 'Authorization: Bearer <key>'",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _not_authenticated(request: Request, state: AppState) -> ApiError:
    """The answer to a request without a valid key: 401, and 429 once its address has sent
    too many of them.

    Only such requests are counted and only they are refused. A request with a valid key is
    never turned away for what others at its address sent, and behind a proxy that address
    is every client's.
    """
    wait_s = state.failed_auth.take(client_address(request))
    if wait_s > 0:
        return ApiError(
            429,
            "auth_rate_limited",
            f"more than {FAILED_AUTH_PER_MINUTE} requests a minute from this address carried "
            "no valid API key",
            headers=retry_after(wait_s),
        )
    return unauthorized()


Auth = Annotated[Caller, Depends(caller)]


async def require_session(store: EventStore, session_id: str, tenant_id: str) -> SessionRecord:
    """The tenant's session. Another tenant's session is as absent as one that never existed,
    and so is one whose id could not be a session's: no store is asked for that."""
    record = (
        await store.get_session(session_id, tenant_id=tenant_id)
        if is_session_id(session_id)
        else None
    )
    if record is None:
        raise not_found(f"session {session_id}")
    return record


async def require_session_room(state: AppState, tenant_id: str) -> None:
    """Refuse with 429 when the tenant keeps as many sessions as it may. Every route that
    creates a session asks this first.

    The count and the creation that follows are two steps, so requests that arrive in the
    same instant can each find room and together pass the limit, by no more than their number.
    """
    limit = state.runtime.config.limits.max_sessions_per_tenant
    if await state.runtime.store.count_sessions(tenant_id) >= limit:
        raise ApiError(
            429,
            "too_many_sessions",
            f"this tenant already keeps {limit} sessions; delete one to make room",
            headers=retry_after(_SESSION_CAP_RETRY_S),
        )


async def _owned_session(session_id: str, state: State, who: Auth) -> SessionRecord:
    return await require_session(state.runtime.store, session_id, who.tenant_id)


Owned = Annotated[SessionRecord, Depends(_owned_session)]

"""What one app instance holds, and the dependencies that give routes a caller and a session."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Annotated

from fastapi import Depends, Request
from starlette.applications import Starlette

from singletree.config import OidcConfig
from singletree.metrics import Metrics
from singletree.protocols import BrowserSession, EventStore, SessionRecord
from singletree.runtime import Runtime
from singletree.sandbox.workspaces import is_session_id
from singletree.server.adminschemas import RecentOverview
from singletree.server.errors import ApiError, not_found, retry_after
from singletree.server.hostcheck import from_own_pages
from singletree.server.oidc import Provider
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
# Sign-ins through the identity provider that one client address may begin in a minute. Each one
# is a row in the store, made for whoever asks.
SIGNIN_STARTS_PER_MINUTE = 30
_READING_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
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
    signin_starts: RateLimiter = field(
        default_factory=lambda: RateLimiter(SIGNIN_STARTS_PER_MINUTE)
    )
    provider: Provider | None = None  # the identity provider, with auth = "oidc"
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
    """Whose request this is as the store sees its key now, or None without a valid key. With
    `auth = "oidc"` a request that brings no key may be signed in by its cookie instead."""
    auth = state.runtime.config.auth
    if auth == "none":
        return Caller(tenant_id=await local_tenant_id(state), key_id=LOCAL_TENANT_NAME)
    secret = bearer_secret(request)
    if secret is not None:
        key = await state.runtime.store.resolve_api_key(secret)
        return None if key is None else Caller(tenant_id=key.tenant_id, key_id=key.id)
    session = await browser_session(request, state) if auth == "oidc" else None
    if session is None:
        return None
    # One request budget for a person, however many browsers they are signed in on.
    return Caller(tenant_id=session.tenant_id, key_id=f"signin:{session.tenant_id}")


def session_cookie(config: OidcConfig) -> str:
    """The name of the cookie that signs a browser in. Over https the prefix makes a browser
    take it only from this host, sent securely: no neighbouring site can plant one."""
    return f"{'__Host-' if config.https else ''}singletree_session"


async def browser_session(request: Request, state: AppState) -> BrowserSession | None:
    """The sign-in whose cookie the request brings, while it has not expired or been ended and
    its address is still let in. Raises 403 for a request that would change something and does
    not come from a page of this deployment."""
    config = state.runtime.config.oidc
    token = request.cookies.get(session_cookie(config))
    if token is None:
        return None
    session = await state.runtime.store.get_browser_session(token)
    # Asked every time, as the admin page asks its list.
    if session is None or config.refusal(session.email, verified=session.verified) is not None:
        return None
    changes = request.method not in _READING_METHODS
    if changes and not from_own_pages(request.headers, config.public_url):
        raise ApiError(
            403,
            "signin_cross_origin",
            "a request signed in by cookie may only change something from this deployment's own "
            "pages; a program sends an API key",
        )
    return session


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


def unauthorized(auth: str) -> ApiError:
    """The answer to a request that shows nobody, on a server with this `auth`."""
    ways = "send a valid API key as 'Authorization: Bearer <key>'"
    return ApiError(
        401,
        "unauthorized",
        f"sign in, or {ways}" if auth == "oidc" else ways,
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
    return unauthorized(state.runtime.config.auth)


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

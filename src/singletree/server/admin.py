"""The routes of the admin page, under /v1/admin: signing in, and what the page shows.

Who may sign in is `admin.emails`. With none the page is off and every route here answers 404.
A sign-in starts with a one-time code made on the command line (`singletree admin link`), or,
with `auth = "oidc"`, from the browser a listed person is signed in on. What comes of either is
a session token of its own kind: an API key opens nothing here, and a session token opens
nothing anywhere else. Apart from signing in and out, every route only reads.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable, Coroutine
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from fastapi.routing import APIRoute

from singletree.protocols import AdminSession, DayUsage, TenantStats
from singletree.server.adminoverview import recent_overview, usage_of
from singletree.server.adminschemas import (
    Day,
    Overview,
    Series,
    SignedIn,
    SignedInAs,
    SignIn,
    User,
    UserDay,
    UserDetail,
    UserKey,
    UserPage,
    UserToday,
)
from singletree.server.errors import ApiError, invalid, not_found, retry_after
from singletree.server.state import (
    API_PREFIX,
    AppState,
    State,
    bearer_secret,
    browser_session,
    client_address,
    state_of,
)
from singletree.store.usage import first_of

logger = logging.getLogger(__name__)

SortBy = Literal["last_active", "name", "created", "runs", "tokens"]
Order = Literal["asc", "desc"]
_DETAIL_DAYS = 30
_OWN_CODE_S = 60.0  # how long the code lives that signs a browser's person in; used at once


class _WhenOn(APIRoute):
    """A route that is not there while the admin page is off: 404, before anything of the
    request is read."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()

        async def handle_when_on(request: Request) -> Response:
            if not state_of(request.app).runtime.config.admin.emails:
                raise not_found("admin page on this server")
            return await handle(request)

        return handle_when_on


router = APIRouter(prefix=f"{API_PREFIX}/admin", route_class=_WhenOn)


async def _signed_in(request: Request, state: State) -> AdminSession:
    token = bearer_secret(request)
    session = None if token is None else await state.runtime.store.get_admin_session(token)
    # The list is asked every time: an address that was taken off it is out at once.
    if session is None or session.email not in state.runtime.config.admin.emails:
        raise ApiError(
            401,
            "unauthorized",
            "sign in to the admin page with a new link",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return session


Admin = Annotated[AdminSession, Depends(_signed_in)]
_SIGNED_IN = [Depends(_signed_in)]


@router.post("/login")
async def login(body: SignIn, request: Request, state: State) -> SignedIn:
    code = body.code if body.code is not None else await _code_of_browser(request, state)
    config = state.runtime.config.admin
    redeemed = await state.runtime.store.redeem_admin_code(
        code, emails=config.emails, session_s=config.session_hours * 3600
    )
    if redeemed is None:
        message = "this sign-in link is wrong, used or expired"
        raise _refused(request, state, ApiError(401, "invalid_code", message))
    session, token = redeemed
    state.metrics.admin_signins.labels("ok").inc()
    # The line has the request's id, as every line written during a request has.
    logger.info("admin sign-in", extra={"email": session.email, "outcome": "ok"})
    return SignedIn(token=token, email=session.email, expires_at=session.expires_at)


async def _code_of_browser(request: Request, state: AppState) -> str:
    """The way in without a link, with `auth = "oidc"`: a code, used at once and seen by
    nobody, for the person signed in to this browser, when the provider has verified their
    address and it is one of `admin.emails`."""
    if state.runtime.config.auth != "oidc":
        raise invalid("body.code: Field required")
    person = await browser_session(request, state)
    if person is None:
        raise ApiError(
            401,
            "unauthorized",
            "sign in first, or use a sign-in link",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not (person.verified and person.email in state.runtime.config.admin.emails):
        message = "this account may not open the admin page"
        raise _refused(request, state, ApiError(403, "not_admin", message))
    code, _ = await state.runtime.store.create_admin_code(person.email, ttl_s=_OWN_CODE_S)
    return code


def _refused(request: Request, state: AppState, answer: ApiError) -> ApiError:
    """`answer`, for a sign-in that is refused: a code that is wrong, used or expired, one for
    all three, or a person who is not an admin. Refusals are counted with the requests without a
    valid key of the same address, and too many of them are answered 429. A good code is never
    refused for them."""
    wait_s = state.failed_auth.take(client_address(request))
    outcome = "limited" if wait_s > 0 else "refused"
    state.metrics.admin_signins.labels(outcome).inc()
    logger.warning("admin sign-in", extra={"outcome": outcome})
    if wait_s > 0:
        return ApiError(
            429,
            "auth_rate_limited",
            "too many failed sign-ins from this address",
            headers=retry_after(wait_s),
        )
    return answer


@router.get("/me")
async def get_me(session: Admin) -> SignedInAs:
    return SignedInAs(email=session.email, expires_at=session.expires_at)


@router.post("/logout", status_code=204, dependencies=_SIGNED_IN)
async def logout(request: Request, state: State) -> None:
    token = bearer_secret(request)
    assert token is not None  # `_signed_in` has found a session with it
    await state.runtime.store.delete_admin_session(token)


@router.get("/overview", dependencies=_SIGNED_IN)
async def get_overview(state: State) -> Overview:
    return await recent_overview(state)


@router.get("/series", dependencies=_SIGNED_IN)
async def get_series(state: State, days: Annotated[int, Query(ge=1, le=365)] = 30) -> Series:
    store, today = state.runtime.store, _today()
    since = first_of(today, days)
    used = await store.read_days(since=since, until=today)
    new = await store.count_new_tenants(since=since, until=today)
    return Series(
        days=tuple(_day(day, used.get(day), new.get(day, 0)) for day in _each(since, today))
    )


@router.get("/users", dependencies=_SIGNED_IN)
async def list_users(
    state: State,
    q: Annotated[str, Query(max_length=200)] = "",
    sort: SortBy = "last_active",
    order: Order | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: str | None = None,
) -> UserPage:
    """Sorted and searched here and not by the store, so that case means the same with every
    store, in every alphabet."""
    everyone = await state.runtime.store.list_tenant_stats(today=_today())
    needle = q.casefold()
    matching = [
        _user(stats)
        for stats in everyone
        if needle in stats.tenant.name.casefold() or needle in (stats.tenant.email or "").casefold()
    ]
    direction: Order = order or ("asc" if sort == "name" else "desc")
    page, next_cursor = _page(matching, sort=sort, order=direction, limit=limit, cursor=cursor)
    return UserPage(
        total=len(everyone), matching=len(matching), users=tuple(page), next_cursor=next_cursor
    )


@router.get("/users/{user_id}", dependencies=_SIGNED_IN)
async def get_user(user_id: str, state: State) -> UserDetail:
    store, today = state.runtime.store, _today()
    found = await store.list_tenant_stats(today=today, tenant_id=user_id)
    if not found:
        raise not_found(f"user {user_id}")
    keys = await store.list_api_keys(user_id)
    since = first_of(today, _DETAIL_DAYS)
    used = await store.read_days(since=since, until=today, tenant_id=user_id)
    days = tuple(
        UserDay(day=day, **usage_of(used.get(day)).model_dump()) for day in _each(since, today)
    )
    now = days[-1]
    return UserDetail(
        user=_user(found[0]),
        keys=tuple(
            UserKey(
                label=key.label,
                prefix=key.prefix,
                created_at=key.created_at,
                last_used_on=key.last_used_on,
            )
            for key in keys
        ),
        days=days,
        today=UserToday(tokens=now.prompt_tokens + now.completion_tokens, runs=now.runs),
    )


def _today() -> date:
    return datetime.now(UTC).date()


def _each(since: date, until: date) -> list[date]:
    return [since + timedelta(days=n) for n in range((until - since).days + 1)]


def _day(day: date, used: DayUsage | None, new_users: int) -> Day:
    return Day(
        day=day,
        active_users=0 if used is None else used.active_tenants,
        new_users=new_users,
        **usage_of(used).model_dump(),
    )


def _user(stats: TenantStats) -> User:
    return User(
        id=stats.tenant.id,
        name=stats.tenant.name,
        email=stats.tenant.email,
        created_at=stats.tenant.created_at,
        last_active_day=stats.last_active_day,
        active_now=stats.active_now,
        sessions=stats.sessions,
        keys=stats.keys,
        runs_30d=stats.runs_30d,
        tokens_30d=stats.tokens_30d,
    )


# A page of users ends where the next one begins: the cursor holds what the last user of it was
# sorted by, and its id, which decides between equals.


def _place(user: User, sort: SortBy) -> tuple[str | int, str]:
    match sort:
        case "name":
            return user.name.casefold(), user.id
        case "created":
            return user.created_at.isoformat(timespec="microseconds"), user.id
        case "runs":
            return user.runs_30d, user.id
        case "tokens":
            return user.tokens_30d, user.id
        case _:  # last_active, and a user never active sorts as the earliest
            day = user.last_active_day
            return "" if day is None else day.isoformat(), user.id


def _page(
    found: list[User], *, sort: SortBy, order: Order, limit: int, cursor: str | None
) -> tuple[list[User], str | None]:
    descending = order == "desc"
    ordered = sorted(found, key=lambda user: _place(user, sort), reverse=descending)
    if cursor is not None:
        last = _read_cursor(cursor, sort, order)
        ordered = [
            user
            for user in ordered
            if (_place(user, sort) < last if descending else _place(user, sort) > last)
        ]
    page = ordered[:limit]
    if len(ordered) <= limit:
        return page, None
    told = json.dumps([sort, order, *_place(page[-1], sort)])
    return page, base64.urlsafe_b64encode(told.encode()).decode()


def _read_cursor(cursor: str, sort: SortBy, order: Order) -> tuple[Any, str]:
    """Where the page before ended. A cursor is only good for the sorting it was made with."""
    bad = invalid("cursor: not one of a list sorted like this")
    try:
        was_sort, was_order, value, user_id = json.loads(base64.urlsafe_b64decode(cursor))
    except (ValueError, TypeError, RecursionError):
        raise bad from None
    kind = int if sort in ("runs", "tokens") else str
    if (was_sort, was_order) != (sort, order) or not (
        type(value) is kind and isinstance(user_id, str)
    ):
        raise bad
    return value, user_id

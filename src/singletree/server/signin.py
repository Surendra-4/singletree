"""Signing in through an identity provider, under /v1/auth, with `auth = "oidc"`.

`login` sends the browser to the provider with a `state` that is kept here, works once, and is
tied to the browser by a cookie of its own, so that nobody can have another finish a sign-in
they began. `callback` checks what comes back (see oidc.py) and starts a session: a random
token in a cookie, of which the store keeps the hash. One person is one tenant, found by the
email address.

A browser reaches both by following links, so what goes wrong there is told to the interface as
a reason code in the address it is sent to, not as an error body.
"""

from __future__ import annotations

import logging
import re
import secrets
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse, Response

from singletree.config import OidcConfig, is_protected_url
from singletree.protocols import Overloaded, PendingSignIn
from singletree.runtime import Runtime
from singletree.server.errors import ApiError
from singletree.server.hostcheck import host_of
from singletree.server.oidc import Provider, SignInFailed
from singletree.server.schemas import AuthConfig, SignedInUser
from singletree.server.state import (
    API_PREFIX,
    LOCAL_TENANT_NAME,
    AppState,
    State,
    browser_session,
    client_address,
    session_cookie,
)
from singletree.store.keys import SIGNIN_FLOW_PREFIX, new_secret

logger = logging.getLogger(__name__)

config_router = APIRouter(prefix=f"{API_PREFIX}/auth")  # there in every mode
router = APIRouter(prefix=f"{API_PREFIX}/auth")  # there with an identity provider

_PENDING_S = 600  # how long a person has to sign in at the provider
# A path of this deployment: printable ASCII, no backslash (a browser reads it as a slash), and
# not the `//` with which an address of another site begins.
_OWN_PATH = re.compile(r"/(?!/)[!-\[\]-~]{0,2000}")


async def start(runtime: Runtime) -> None:
    """At startup: say what the configuration leaves open, and end the sessions of addresses it
    no longer lets in, so that they stay ended if it lets them in again."""
    config = runtime.config.oidc
    if not (config.allowed_domains or config.allowed_emails):
        logger.warning(
            "anyone %s vouches for may sign in: oidc.allowed_domains and oidc.allowed_emails "
            "are both empty",
            config.provider_name,
        )
    if not config.require_verified_email:
        logger.warning(
            "oidc.require_verified_email is false: whoever can give themselves an address at the "
            "provider signs in as its owner"
        )
    if not is_protected_url(config.public_url):
        logger.warning("oidc.public_url is not https: sign-ins cross the network in the clear")
    for session in await runtime.store.list_browser_sessions():
        if config.refusal(session.email, verified=True) is not None:
            await runtime.store.delete_browser_sessions(email=session.email)


@config_router.get("/config")
async def auth_config(state: State) -> AuthConfig:
    config = state.runtime.config
    provider = config.oidc.provider_name if config.auth == "oidc" else None
    return AuthConfig(auth=config.auth, provider=provider)


@router.get("/login")
async def login(
    request: Request,
    state: State,
    return_to: str = "/",
    choose: bool = False,
    moved: bool = False,
) -> Response:
    """`choose` asks the provider to offer its accounts; `moved` is set by this route itself."""
    config, provider = state.runtime.config.oidc, _provider(state)
    # The cookie that ties the sign-in to this browser is that of the host it is set at, and the
    # provider sends the browser to the host of `public_url`: the sign-in has to begin there.
    # By the name alone, since a browser shares cookies between the ports of a host.
    public_host = host_of(urlsplit(config.public_url).netloc)
    if not moved and host_of(request.headers.get("host", "")) != public_host:
        # `moved` ends it after one step, also behind a proxy that names the host otherwise.
        query = "&".join(filter(None, (request.url.query, "moved=1")))
        own_address = f"{config.public_url}{API_PREFIX}/auth/login?{query}"
        return RedirectResponse(own_address, status_code=303)
    back = return_to if _OWN_PATH.fullmatch(return_to) else "/"
    if state.signin_starts.take(client_address(request)) > 0:
        detail = "too many sign-ins were begun from this address"
        return _sent_back(state, SignInFailed("rate_limited", detail), back)
    # One secret for a browser, so that signing in from two of its tabs works.
    flow = request.cookies.get(_flow_cookie(config)) or new_secret(SIGNIN_FLOW_PREFIX)
    pending = PendingSignIn(
        nonce=secrets.token_urlsafe(32), verifier=secrets.token_urlsafe(48), return_to=back
    )
    try:
        sent_as = await state.runtime.store.create_pending_sign_in(
            pending, browser=flow, ttl_s=_PENDING_S
        )
        url = await provider.authorization_url(
            state=sent_as, nonce=pending.nonce, verifier=pending.verifier, choose=choose
        )
    except SignInFailed as failed:
        return _failed(request, state, failed, back)
    except Overloaded:
        busy = SignInFailed("server_busy", "the store is overloaded")
        return _failed(request, state, busy, back)
    response = RedirectResponse(url, status_code=303)
    _set_cookie(response, config, _flow_cookie(config), flow, max_age=_PENDING_S)
    return response


@router.get("/callback")
async def callback(
    request: Request,
    state: State,
    code: str | None = None,
    sent_as: Annotated[str | None, Query(alias="state")] = None,
    error: str | None = None,
) -> Response:
    back = "/"  # where a failure is told while it is not known where the sign-in began
    try:
        pending = await _redeem(request, state, sent_as)
        back = pending.return_to
        return await _sign_in(request, state, pending, code=code, error=error)
    except SignInFailed as failed:
        return _failed(request, state, failed, back)
    except Overloaded:
        busy = SignInFailed("server_busy", "the store is overloaded")
        return _failed(request, state, busy, back)


async def _redeem(request: Request, state: AppState, sent_as: str | None) -> PendingSignIn:
    """The sign-in that this browser began with the state `sent_as`, which is thereby used up."""
    flow = request.cookies.get(_flow_cookie(state.runtime.config.oidc))
    if sent_as is not None and flow is not None:
        pending = await state.runtime.store.redeem_pending_sign_in(sent_as, browser=flow)
        if pending is not None:
            return pending
    raise SignInFailed("invalid_state", "unknown, used, expired or begun in another browser")


async def _sign_in(
    request: Request,
    state: AppState,
    pending: PendingSignIn,
    *,
    code: str | None,
    error: str | None,
) -> Response:
    config, store = state.runtime.config.oidc, state.runtime.store
    if error is not None:
        reason = "cancelled" if error == "access_denied" else "provider_error"
        raise SignInFailed(reason, f"the provider answered {error[:100]!r}")
    if not code:
        raise SignInFailed("provider_error", "the provider sent no code")

    who = await _provider(state).identify(code, nonce=pending.nonce, verifier=pending.verifier)
    refusal = config.refusal(who.email, verified=who.verified)
    if refusal is not None:
        raise SignInFailed(refusal, who.email)

    # A tenant called "local" is the one a server without keys works in.
    name = who.email if who.name in ("", LOCAL_TENANT_NAME) else who.name
    tenant = await store.tenant_for_email(who.email, name=name)
    earlier = request.cookies.get(session_cookie(config))
    if earlier is not None:
        await store.delete_browser_session(earlier)
    session_s = config.session_hours * 3600
    _, token = await store.create_browser_session(
        tenant.id,
        email=who.email,
        name=who.name or who.email,
        verified=who.verified,
        session_s=session_s,
    )
    state.metrics.signins.labels("ok").inc()
    logger.info("sign-in", extra={"email": who.email, "outcome": "ok"})
    response = RedirectResponse(f"{config.public_url}{pending.return_to}", status_code=303)
    _set_cookie(response, config, session_cookie(config), token, max_age=session_s)
    return response


def _failed(request: Request, state: AppState, failed: SignInFailed, back: str) -> Response:
    """A sign-in that did not work. These are counted with the requests without a valid key of
    the same address, and past their limit the interface is told that there are too many."""
    if state.failed_auth.take(client_address(request)) > 0:
        failed = SignInFailed("rate_limited", failed.detail)
    return _sent_back(state, failed, back)


def _sent_back(state: AppState, failed: SignInFailed, back: str) -> Response:
    """Send the browser to the page the sign-in was begun at, with the reason in its address."""
    state.metrics.signins.labels(failed.reason).inc()
    logger.warning("sign-in", extra={"outcome": failed.reason, "detail": failed.detail})
    public_url = state.runtime.config.oidc.public_url
    address = f"{public_url}{_with_reason(back, failed.reason)}"
    return RedirectResponse(address, status_code=303)


def _with_reason(path: str, reason: str) -> str:
    """`path` with `signin_error=reason` in its query, in place of one it had, and so before its
    fragment."""
    address, hash_mark, fragment = path.partition("#")
    address, _, query = address.partition("?")
    kept = [pair for pair in query.split("&") if pair.partition("=")[0] not in ("", "signin_error")]
    query = "&".join([*kept, f"signin_error={reason}"])
    return f"{address}?{query}{hash_mark}{fragment}"


@router.get("/me")
async def me(request: Request, state: State) -> SignedInUser:
    session = await browser_session(request, state)
    if session is None:
        raise _not_signed_in()
    return SignedInUser(
        email=session.email,
        name=session.name,
        tenant_id=session.tenant_id,
        expires_at=session.expires_at,
    )


@router.post("/logout", status_code=204)
async def logout(request: Request, response: Response, state: State) -> None:
    config = state.runtime.config.oidc
    if await browser_session(request, state) is None:
        raise _not_signed_in()
    await state.runtime.store.delete_browser_session(request.cookies[session_cookie(config)])
    response.delete_cookie(
        session_cookie(config), path="/", secure=config.https, httponly=True, samesite="lax"
    )


def _not_signed_in() -> ApiError:
    return ApiError(401, "unauthorized", "not signed in")


def _provider(state: AppState) -> Provider:
    assert state.provider is not None  # these routes are there only with one
    return state.provider


def _flow_cookie(config: OidcConfig) -> str:
    return f"{'__Host-' if config.https else ''}singletree_signin"


def _set_cookie(
    response: Response, config: OidcConfig, name: str, value: str, *, max_age: int
) -> None:
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        path="/",
        secure=config.https,
        httponly=True,
        samesite="lax",
    )

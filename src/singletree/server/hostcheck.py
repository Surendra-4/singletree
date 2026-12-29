"""Which Host and Origin headers a request may carry.

A browser sends a page's requests to whatever address the page's host name resolves to, with
that name in the Host header. So a page of a stranger's site can reach a server on the
visitor's own machine or network by pointing its name there (DNS rebinding), and on a server
that asks for no key (`auth = "none"`) nothing else stops it from reading and driving every
session. Such a server therefore answers only to its own names, and refuses what a page of
another origin sends it, which the browser marks with an Origin header.
"""

from __future__ import annotations

from collections.abc import Collection

from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from singletree.config import ServerConfig
from singletree.server.errors import error_response

_LOOPBACK = ("localhost", "127.0.0.1", "::1")
# Values of `host` that name no one address. They are compared with, never listened on here.
EVERY_ADDRESS = frozenset({"", "0.0.0.0", "::"})  # noqa: S104
# Probes are sent by whatever watches the process, to an address and not to a name.
_PROBE_PATHS = frozenset({"/healthz", "/readyz"})
_SHOWN_CHARS = 253  # the longest host name there is; more of a header is not worth repeating


def from_own_pages(headers: Headers, origin: str) -> bool:
    """Whether a browser says that a request comes from a page of `origin`. A request that
    changes something has to show this when a cookie signs it in, because a browser sends the
    cookie along with what other sites' pages make it send. A browser states both headers
    truthfully, and at least one of them on every such request."""
    site = headers.get("sec-fetch-site")
    if site is not None:
        return site == "same-origin"
    return headers.get("origin") == origin


def allowed_hosts(config: ServerConfig) -> frozenset[str]:
    """The host names a request may be addressed to; empty means any.

    Left unset, a server without keys answers to the names of this machine itself, and to
    the address it was told to listen on when that is one address. A server with keys
    answers to any name: its requests are let in by their key, which no page of another site
    holds.
    """
    if config.allowed_hosts is not None:
        return frozenset(_split(name)[0] for name in config.allowed_hosts)
    if config.auth != "none":
        return frozenset()
    own = () if config.host in EVERY_ADDRESS else (config.host,)
    return frozenset(_split(name)[0] for name in (*_LOOPBACK, *own))


class HostCheck:
    """Refuses a request addressed to a host this server does not answer to with 421, and,
    with `same_origin`, one that carries the Origin of another site with 403.

    An Origin is another site's when its host or port differs from the Host header's (a port
    left out on both sides is equal) and it is not one of `cors_origins`. That includes
    reads: with no key to ask for, the answer to a GET is as open as the effect of a POST.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        hosts: frozenset[str],
        same_origin: bool,
        cors_origins: Collection[str],
    ) -> None:
        self._app = app
        self._hosts = hosts
        self._same_origin = same_origin
        self._cors_origins = frozenset(cors_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] not in _PROBE_PATHS:
            refusal = self._refusal(Headers(scope=scope))
            if refusal is not None:
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)

    def _refusal(self, headers: Headers) -> Response | None:
        addressed_to = _split(headers.get("host", ""))
        if self._hosts and addressed_to[0] not in self._hosts:
            return error_response(
                421,
                "host_not_allowed",
                f"this server does not answer to the host name {addressed_to[0][:_SHOWN_CHARS]!r}; "
                "add the name to allowed_hosts if it is one of the server's own",
            )
        origin = headers.get("origin")
        if self._same_origin and origin is not None and not self._is_ours(origin, addressed_to):
            return error_response(
                403,
                "cross_origin",
                "this server asks for no key, so it takes requests only from its own pages; "
                "add the origin to cors_origins to let another site's pages in",
            )
        return None

    def _is_ours(self, origin: str, addressed_to: tuple[str, str]) -> bool:
        if origin in self._cors_origins or "*" in self._cors_origins:
            return True
        _, has_host, authority = origin.partition("://")  # `null` has none
        return bool(has_host) and _split(authority) == addressed_to


def host_of(authority: str) -> str:
    """The host name of `host[:port]`: in lower case, without brackets or a dot at its end."""
    return _split(authority)[0]


def _split(authority: str) -> tuple[str, str]:
    """The host and the port of `host[:port]`, in lower case; the port is empty when none is
    written. An IPv6 address is taken with or without its brackets, and without them it has
    no port: its colons are its own."""
    authority = authority.strip().lower()
    if authority.startswith("["):
        host, _, rest = authority[1:].partition("]")
        return host, rest.removeprefix(":")
    if authority.count(":") == 1:
        host, _, port = authority.partition(":")
        return host.removesuffix("."), port
    return authority.removesuffix("."), ""

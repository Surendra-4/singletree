"""ASGI middleware: request ids, the access log and request metrics, the answer to a bug,
response security headers and request body limits.

These are plain ASGI callables, not `BaseHTTPMiddleware`, so a streamed response passes
through them untouched.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Mapping

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from singletree.ids import new_id
from singletree.logs import request_id
from singletree.metrics import Metrics
from singletree.server.errors import ApiError, error_response
from singletree.server.state import API_PREFIX

logger = logging.getLogger(__name__)
access_log = logging.getLogger("singletree.access")

REQUEST_ID_HEADER = "X-Request-ID"
# An id a proxy or a client may give a request: enough for the formats in use, and nothing that
# would need quoting in a log or a header.
_USABLE_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")
# Routes that monitors ask for every few seconds: their lines are of use when something is wrong.
_WATCHED = frozenset({"/healthz", "/readyz", "/metrics"})
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


class RequestRecorder:
    """Gives each request its id, and once it is over counts it, times it and writes its line
    in the access log. It runs outside everything else, so every answer has the id.

    A request is told by its route template and a known method, so neither ids in paths nor
    made-up methods can multiply the series. The log has no more than that either: a path, a
    query string and a client's address can each say what a person works on or where, and
    whoever needs the address has it in the log of the reverse proxy.
    """

    def __init__(self, app: ASGIApp, *, metrics: Metrics) -> None:
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        asked_for = Headers(scope=scope).get(REQUEST_ID_HEADER, "")
        this_request = asked_for if _USABLE_ID.fullmatch(asked_for) else new_id("req")
        # Not reset afterwards: the server runs each request in a context of its own, and what it
        # still has to log about this one belongs to it.
        request_id.set(this_request)
        started = time.monotonic()
        began: float | None = None  # when the answer did
        status = 500  # what the client gets when the app raises before it answers

        async def with_id(message: Message) -> None:
            nonlocal began, status
            if message["type"] == "http.response.start":
                began, status = time.monotonic(), message["status"]
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = this_request
            await send(message)

        try:
            await self._app(scope, receive, with_id)
        finally:
            ended = time.monotonic()
            method, route = _method(scope), _route(scope)
            self._metrics.http_requests.labels(method, route, str(status)).inc()
            seconds = self._metrics.http_request_seconds
            seconds.labels(method, route, f"{status // 100}xx").observe((began or ended) - started)
            access_log.log(
                logging.DEBUG if route in _WATCHED and status < 400 else logging.INFO,
                "request",
                extra={
                    "method": method,
                    "route": route,
                    "status": status,
                    "duration_ms": round((ended - started) * 1000, 1),
                },
            )


class UnhandledErrors:
    """Answers a request that met a bug: logs the traceback, counts it, and says 500 with the
    id to ask about.

    The exception ends here. Passed on, the server would log the same traceback once more.
    When the answer has already begun it can only be cut off: a server that sees an app return
    in the middle of one closes the connection, which is how the client can tell.
    """

    def __init__(self, app: ASGIApp, *, metrics: Metrics) -> None:
        self._app = app
        self._metrics = metrics

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        began = False

        async def watched(message: Message) -> None:
            nonlocal began
            began = True
            await send(message)

        try:
            await self._app(scope, receive, watched)
        except Exception:
            logger.exception(
                "unhandled error", extra={"method": _method(scope), "route": _route(scope)}
            )
            self._metrics.unhandled_errors.inc()
            if not began:
                message = f"the server failed to handle this request (id {request_id.get()})"
                await error_response(500, "internal", message)(scope, receive, send)


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def add_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in _SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
                if scope["path"].startswith(f"{API_PREFIX}/"):
                    # What the API answers is one tenant's: no cache on the way keeps a copy.
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self._app(scope, receive, add_headers)


class BodyLimit:
    """Refuses request bodies over a size limit with 413, per path or by default.

    A declared Content-Length is refused up front. A body without one is counted as it
    arrives; passing the limit raises an ApiError in whoever is reading the body, which the
    app's error handlers answer.
    """

    def __init__(self, app: ASGIApp, *, default: int, by_path: Mapping[str, int]) -> None:
        self._app = app
        self._default = default
        self._by_path = by_path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        limit = self._by_path.get(scope["path"], self._default)
        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdigit() and int(declared) > limit:
            error = _too_large(limit)
            response = error_response(error.status_code, error.kind, error.message)
            await response(scope, receive, send)
            return
        received = 0

        async def counted_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _too_large(limit)
            return message

        await self._app(scope, counted_receive, send)


def _too_large(limit: int) -> ApiError:
    return ApiError(413, "body_too_large", f"the request body is over {limit} bytes")


def _method(scope: Scope) -> str:
    method: str = scope["method"]
    return method if method in _METHODS else "other"


def _route(scope: Scope) -> str:
    """The route template, known once the app has routed the request."""
    template: str = getattr(scope.get("route"), "path", "unmatched")
    return template

"""The API's error format: every failure is `{"error": {"kind", "message"}}`."""

from __future__ import annotations

import logging
import math
from collections.abc import Iterable, Mapping, Sequence
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from singletree.protocols import (
    NotFound,
    Overloaded,
    SandboxBusy,
    SandboxError,
    SandboxUnavailable,
)

logger = logging.getLogger(__name__)

# A sandbox gets room when a command in another one ends, which no clock predicts; this is
# how long a client should wait before it asks again.
_SANDBOX_BUSY_RETRY_S = 5.0


class ApiError(HTTPException):
    """A failure with a machine-readable kind.

    It is an HTTPException so that FastAPI lets it through wherever it is raised, including
    while the request body is still being read.
    """

    def __init__(
        self, status_code: int, kind: str, message: str, *, headers: Mapping[str, str] | None = None
    ) -> None:
        super().__init__(status_code, detail=message, headers=headers)
        self.kind = kind
        self.message = message


def retry_after(seconds: float) -> dict[str, str]:
    """The header for a 429 or a 503: whole seconds, at least one."""
    return {"Retry-After": str(max(1, math.ceil(seconds)))}


def invalid(message: str) -> ApiError:
    return ApiError(422, "invalid_request", message)


def not_found(what: str) -> ApiError:
    return ApiError(404, "not_found", f"no {what}")


def describe_validation(error: ValidationError, *, prefix: str = "") -> str:
    """One `where: what` clause per problem; `prefix` names the field that was validated."""
    return _clauses(((prefix, *e["loc"]) if prefix else e["loc"], e["msg"]) for e in error.errors())


def _clauses(problems: Iterable[tuple[Sequence[int | str], str]]) -> str:
    return "; ".join(f"{'.'.join(str(part) for part in loc)}: {msg}" for loc, msg in problems)


def error_body(kind: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"kind": kind, "message": message}}


def error_response(
    status_code: int, kind: str, message: str, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(error_body(kind, message), status_code=status_code, headers=headers)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    if isinstance(exc, ApiError):
        return error_response(exc.status_code, exc.kind, exc.message, exc.headers)
    kind = HTTPStatus(exc.status_code).phrase.lower().replace(" ", "_")
    return error_response(exc.status_code, kind, str(exc.detail), exc.headers)


async def _invalid_request(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    message = _clauses((tuple(e["loc"]), str(e["msg"])) for e in exc.errors())
    # The name of an unknown field is the sender's own text and need not be valid Unicode,
    # which no answer can hold.
    return error_response(422, "invalid_request", message.encode(errors="replace").decode())


async def _not_found(request: Request, exc: Exception) -> JSONResponse:
    return error_response(404, "not_found", f"no {exc}")


async def _client_left(request: Request, exc: Exception) -> JSONResponse:
    """The client went away in the middle of its request body. Nobody reads this answer: it
    is there so that the log and the metrics do not take it for a fault of the server."""
    return error_response(400, "client_disconnected", "the request body did not arrive in full")


async def _overloaded(request: Request, exc: Exception) -> JSONResponse:
    """Not logged: under overload this is the answer to most requests, and the request
    counter already tells them apart by status."""
    assert isinstance(exc, Overloaded)
    return error_response(
        503,
        "overloaded",
        "the server has more work than it can take right now; try again shortly",
        retry_after(exc.retry_after_s),
    )


async def _sandbox_error(request: Request, exc: Exception) -> JSONResponse:
    return error_response(400, "sandbox_error", str(exc))


async def _sandbox_busy(request: Request, exc: Exception) -> JSONResponse:
    """Load, not a fault: it is not logged, and the caller is told when to come back."""
    return error_response(
        503,
        "sandbox_busy",
        "every sandbox the server may run at once is in use; try again shortly",
        retry_after(_SANDBOX_BUSY_RETRY_S),
    )


async def _sandbox_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """The detail (a daemon error, a path) is for the server log, not for the caller."""
    logger.error("sandbox unavailable", exc_info=exc)
    return error_response(503, "sandbox_unavailable", "the sandbox is not available")


def install_error_handlers(app: FastAPI) -> None:
    """Any other exception is a bug, which `middleware.UnhandledErrors` answers."""
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    app.add_exception_handler(ClientDisconnect, _client_left)
    app.add_exception_handler(NotFound, _not_found)
    app.add_exception_handler(Overloaded, _overloaded)
    app.add_exception_handler(SandboxError, _sandbox_error)
    app.add_exception_handler(SandboxBusy, _sandbox_busy)
    app.add_exception_handler(SandboxUnavailable, _sandbox_unavailable)

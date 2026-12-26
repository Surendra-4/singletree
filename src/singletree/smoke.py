"""`singletree smoke`: one message through a running deployment, sent the way a client sends it.

It covers what a deploy can break: the way to the server through whatever stands in front of it,
the store, the model, the worker, the sandbox (the harness lists the workspace before it asks the
model), and an event stream that a proxy may hold back. It takes any model, so it asks for no
particular answer, only for a run that completes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import sys
import time
from collections.abc import Awaitable

import httpx
from pydantic import ValidationError

from singletree.events import Event, RunCompleted
from singletree.protocols import SessionRecord, SingletreeError
from singletree.server.schemas import EventPage

KEY_ENV = "SMOKE_KEY"  # keeps a key out of the process list; SINGLETREE_* names are server options

_MESSAGE = "Reply with the single word: ready. Do not use any tools."
_REQUEST_TIMEOUT_S = 30.0
_SILENCE_S = 45.0  # the server sends a ping every 15 seconds, so silence is not the model's
_BODY_CHARS = 500  # of an unexpected answer, enough to say what is wrong


class SmokeFailed(SingletreeError):
    """A step did not do what it should. The message names the step and says what happened."""


class _Unexpected(Exception):
    """An answer that is not the one a working deployment gives."""


def add_smoke_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "smoke",
        help="check a running deployment: send one message, wait for the run, delete the session",
    )
    parser.add_argument(
        "--url", required=True, help="the server, for example https://singletree.example.com"
    )
    parser.add_argument(
        "--key",
        default=os.environ.get(KEY_ENV),
        help=f"an API key (default: ${KEY_ENV}); a server with auth = none needs none",
    )
    parser.add_argument(
        "--timeout-s",
        type=float,
        default=300.0,
        help="a run that has not ended after this long is a failure (default: 300)",
    )
    parser.set_defaults(func=_smoke)


async def _smoke(args: argparse.Namespace) -> None:
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs a line for every request
    headers = {"Authorization": f"Bearer {args.key}"} if args.key else {}
    async with httpx.AsyncClient(
        base_url=args.url, headers=headers, timeout=_REQUEST_TIMEOUT_S
    ) as http:
        await smoke(http, run_timeout_s=args.timeout_s)


async def smoke(http: httpx.AsyncClient, *, run_timeout_s: float) -> None:
    """Print a line for every step that works. Raises SmokeFailed at the first that does not,
    after deleting the session if there is one."""
    await _step("health", _ask(http, "GET", "/healthz", expect=200))
    await _step("readiness", _ask(http, "GET", "/readyz", expect=200))
    created = await _step(
        "create a session",
        _ask(http, "POST", "/v1/sessions", expect=201, json={"title": "Smoke test"}),
    )
    session = f"/v1/sessions/{SessionRecord.model_validate_json(created.content).id}"
    try:
        await _step(
            "post a message",
            _ask(http, "POST", f"{session}/messages", expect=202, json={"text": _MESSAGE}),
        )
        await _step("wait for the run", _run_completes(http, session, run_timeout_s))
        await _step("read the events back", _log_is_whole(http, session))
    except SmokeFailed:
        with contextlib.suppress(httpx.HTTPError):
            await http.delete(session)
        raise
    await _step("delete the session", _ask(http, "DELETE", session, expect=204))


async def _step[T](name: str, work: Awaitable[T]) -> T:
    started = time.monotonic()
    try:
        result = await work
    except (httpx.HTTPError, ValidationError, _Unexpected) as error:
        # Some of httpx's errors, its timeouts among them, have no text of their own.
        why = str(error) or type(error).__name__
        raise SmokeFailed(f"failed: {name}: {why}") from error
    sys.stdout.write(f"ok  {name} ({time.monotonic() - started:.2f} s)\n")
    sys.stdout.flush()
    return result


async def _ask(
    http: httpx.AsyncClient, method: str, path: str, *, expect: int, json: object = None
) -> httpx.Response:
    response = await http.request(method, path, json=json)
    _check_status(response, expect)
    return response


def _check_status(response: httpx.Response, expect: int) -> None:
    if response.status_code != expect:
        raise _Unexpected(
            f"{response.request.method} {response.request.url} answered {response.status_code}, "
            f"not {expect}: {response.text[:_BODY_CHARS]}"
        )


async def _run_completes(http: httpx.AsyncClient, session: str, timeout_s: float) -> None:
    try:
        async with asyncio.timeout(timeout_s):
            run = await _end_of_run(http, session)
    except TimeoutError:
        raise _Unexpected(f"the run had not ended after {timeout_s:g} s") from None
    if run.status != "completed":
        why = f": {run.error.message}" if run.error else ""
        raise _Unexpected(f"the run ended as {run.status}{why}")


async def _end_of_run(http: httpx.AsyncClient, session: str) -> RunCompleted:
    """The `run.completed` event, read from the stream as a browser reads it."""
    timeout = httpx.Timeout(_REQUEST_TIMEOUT_S, read=_SILENCE_S)
    try:
        async with http.stream("GET", f"{session}/stream", timeout=timeout) as response:
            if response.status_code != 200:
                await response.aread()
            _check_status(response, 200)
            frame = ""
            async for line in response.aiter_lines():
                field, _, value = line.partition(": ")
                if field == "event":
                    frame = value
                elif field == "data" and frame == "event":  # the others are live output
                    data = Event.model_validate_json(value).data
                    if isinstance(data, RunCompleted):
                        return data
    except httpx.ReadTimeout:
        raise _Unexpected(
            f"nothing arrived on the event stream for {_SILENCE_S:g} s, not even a ping: "
            "is a proxy holding it back?"
        ) from None
    raise _Unexpected("the event stream ended before the run did")


async def _log_is_whole(http: httpx.AsyncClient, session: str) -> None:
    response = await _ask(http, "GET", f"{session}/events?limit=1000", expect=200)
    page = EventPage.model_validate_json(response.content)
    if [event.seq for event in page.events] != list(range(1, page.head_seq + 1)):
        raise _Unexpected(f"{len(page.events)} events came back of a log of {page.head_seq}")
    if not any(isinstance(event.data, RunCompleted) for event in page.events):
        raise _Unexpected("the log has no run.completed")

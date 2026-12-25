"""A streaming client for the event stream.

`httpx.ASGITransport` collects a whole response before returning it, which an endless stream
never lets it do. This speaks ASGI to the app directly and hands frames over as they are sent.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import FastAPI
from pydantic import JsonValue
from starlette.types import Message, Scope

_TIMEOUT_S = 2.0  # how long a test waits for something that should already be on its way


@dataclass(frozen=True)
class Frame:
    event: str | None  # "event", "delta", or None for a comment
    id: int | None
    data: dict[str, JsonValue]
    comment: str | None


class Stream:
    def __init__(self) -> None:
        self.status = 0
        self.headers: dict[str, str] = {}
        self._messages: asyncio.Queue[Message] = asyncio.Queue()
        self._buffer = b""
        self._ended = False

    async def send(self, message: Message) -> None:
        await self._messages.put(message)

    async def start(self) -> None:
        message = await asyncio.wait_for(self._messages.get(), _TIMEOUT_S)
        assert message["type"] == "http.response.start"
        self.status = message["status"]
        self.headers = {k.decode(): v.decode() for k, v in message["headers"]}

    async def body(self) -> bytes:
        """The rest of the response, for one that ends on its own."""
        while not self._ended:
            await self._read()
        return self._buffer

    async def frame(self) -> Frame:
        while b"\n\n" not in self._buffer:
            assert not self._ended, "the stream ended"
            await self._read()
        return self._pop_frame()

    async def frames(self, count: int) -> list[Frame]:
        return [await self.frame() for _ in range(count)]

    def arrived(self) -> list[Frame]:
        """The frames that have arrived and were not read yet, without waiting for more."""
        while not self._messages.empty():
            self._take(self._messages.get_nowait())
        frames = []
        while b"\n\n" in self._buffer:
            frames.append(self._pop_frame())
        return frames

    async def ended(self) -> bool:
        """Whether the server closes the stream without sending anything more."""
        while not self._ended:
            await self._read()
        return self._buffer == b""

    async def silent(self, for_s: float = 0.02) -> bool:
        """Whether nothing is waiting to be read and nothing arrives for a moment."""
        if self._buffer:
            return False
        try:
            await asyncio.wait_for(self._read(), for_s)
        except TimeoutError:
            return True
        return False

    async def _read(self) -> None:
        self._take(await asyncio.wait_for(self._messages.get(), _TIMEOUT_S))

    def _take(self, message: Message) -> None:
        assert message["type"] == "http.response.body"
        self._buffer += message.get("body", b"")
        self._ended = not message.get("more_body", False)

    def _pop_frame(self) -> Frame:
        block, self._buffer = self._buffer.split(b"\n\n", 1)
        fields = dict(line.split(": ", 1) for line in block.decode().split("\n"))
        return Frame(
            event=fields.get("event"),
            id=int(fields["id"]) if "id" in fields else None,
            data=json.loads(fields["data"]) if "data" in fields else {},
            comment=fields.get(""),
        )


def get_scope(path: str, *, secret: str | None, headers: dict[str, str] | None = None) -> Scope:
    """The ASGI scope of a GET for `path` (query string included)."""
    route, _, query = path.partition("?")
    sent = {**(headers or {}), **({"authorization": f"Bearer {secret}"} if secret else {})}
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": route,
        "raw_path": route.encode(),
        "query_string": query.encode(),
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in sent.items()],
        "server": ("test", 80),
        "client": ("127.0.0.1", 50000),
    }


@contextlib.asynccontextmanager
async def open_stream(
    app: FastAPI, path: str, *, secret: str | None, headers: dict[str, str] | None = None
) -> AsyncIterator[Stream]:
    """GET `path` (query string included) and yield the response as it streams. Leaving the
    block disconnects, the way a browser tab closing does."""
    scope = get_scope(path, secret=secret, headers=headers)
    disconnected = asyncio.Event()
    request_sent = False

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    stream = Stream()
    call = asyncio.create_task(app(scope, receive, stream.send))
    try:
        await stream.start()
        yield stream
    finally:
        disconnected.set()
        await asyncio.wait_for(call, _TIMEOUT_S)

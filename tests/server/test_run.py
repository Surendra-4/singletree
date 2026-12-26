"""The server under real uvicorn, on a loopback port the system picks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
from collections.abc import AsyncIterator

import httpx
import pytest

from singletree.events import SessionConfig
from singletree.runtime import Runtime
from singletree.server import build_server

from .fakes import FakeSandboxes
from .harness import make_runtime


async def collect(lines: AsyncIterator[str]) -> list[str]:
    return [line async for line in lines]


async def test_stopping_the_server_ends_open_streams_and_closes_the_runtime() -> None:
    runtime = make_runtime()
    tenant = await runtime.store.create_tenant("first")
    _, secret = await runtime.store.create_api_key(tenant.id)
    session = await runtime.store.create_session(tenant.id, SessionConfig())
    # A socket that already listens: the client can connect before uvicorn has started.
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = build_server(runtime)
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        async with (
            httpx.AsyncClient(
                base_url=f"http://127.0.0.1:{port}",
                headers={"Authorization": f"Bearer {secret}"},
                trust_env=False,
            ) as client,
            client.stream("GET", f"/v1/sessions/{session.id}/stream") as response,
        ):
            lines = response.aiter_lines()
            assert response.status_code == 200
            assert await anext(lines) == "id: 1"

            server.should_exit = True

            rest = await asyncio.wait_for(collect(lines), 5)
            assert rest[:1] == ["event: event"]
            assert not any(line.startswith("id:") for line in rest)
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, 10)

    assert isinstance(runtime.sandboxes, FakeSandboxes)
    assert runtime.sandboxes.closed


@contextlib.asynccontextmanager
async def serving(runtime: Runtime) -> AsyncIterator[int]:
    """The server on a port of its own, until the block ends."""
    listener = socket.create_server(("127.0.0.1", 0))
    server = build_server(runtime)
    task = asyncio.create_task(server.serve(sockets=[listener]))
    try:
        yield listener.getsockname()[1]
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)


async def raw(port: int, request: str) -> tuple[list[str], bytes]:
    """Send this text and return the head of the answer, line by line, and what follows it."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(request.replace("\n", "\r\n").encode())
        await writer.drain()
        head, _, body = (await asyncio.wait_for(reader.read(), 10)).partition(b"\r\n\r\n")
        return head.decode().split("\r\n"), body
    finally:
        writer.close()


@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
async def test_head_is_answered_like_get_without_the_body(path: str) -> None:
    """Some uptime monitors ask with HEAD."""
    ask = f"{{}} {path} HTTP/1.1\nHost: test\nConnection: close\n\n"
    async with serving(make_runtime()) as port:
        get, content = await raw(port, ask.format("GET"))
        head, nothing = await raw(port, ask.format("HEAD"))

    def comparable(lines: list[str]) -> list[str]:
        return [line for line in lines if not line.lower().startswith(("date:", "x-request-id:"))]

    assert get[0] == "HTTP/1.1 200 OK"
    assert content != b""
    assert comparable(head) == comparable(get)
    assert nothing == b""


async def test_uvicorn_logs_no_address_and_no_query_string(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The app writes the access log. A request for a WebSocket, which nothing here answers,
    is one like any other."""
    caplog.set_level(logging.DEBUG)
    upgrade = (
        "Upgrade: websocket\nSec-WebSocket-Version: 13\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA=="
    )
    async with serving(make_runtime()) as port:
        plain, _ = await raw(
            port, "GET /v1/x?path=plans.txt HTTP/1.1\nHost: test\nConnection: close\n\n"
        )
        socket_like, _ = await raw(
            port,
            "GET /v1/x?path=plans.txt HTTP/1.1\nHost: test\n"
            f"Connection: upgrade, close\n{upgrade}\n\n",
        )

    assert plain[0] == "HTTP/1.1 404 Not Found"
    assert socket_like[0] == "HTTP/1.1 404 Not Found"
    assert [record.name for record in caplog.records].count("singletree.access") == 2
    assert "plans.txt" not in caplog.text
    assert "127.0.0.1:" not in "".join(
        record.getMessage() for record in caplog.records if "running on" not in record.getMessage()
    )

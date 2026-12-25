"""The server under real uvicorn, on a loopback port the system picks."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator

import httpx

from singletree.events import SessionConfig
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

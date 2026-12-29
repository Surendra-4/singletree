"""What the MCP tests share: the demo server's configuration, a manager over it, the same
server over HTTP, and a call made the way the engine makes one."""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import uvicorn
from demo_server import Demo
from pydantic import JsonValue

from singletree.config import McpServerConfig
from singletree.events import Budgets, Features, SessionConfig
from singletree.mcpclient import McpManager
from singletree.protocols import Sandbox, ToolContext, ToolOutput, ToolSpec

SERVER = Path(__file__).with_name("demo_server.py")


def stdio(name: str = "demo", *flags: str, **options: Any) -> McpServerConfig:
    command = (sys.executable, str(SERVER), *flags)
    return McpServerConfig(name=name, command=command, **{"timeout_s": 30, **options})


def remote(url: str, name: str = "web", **options: Any) -> McpServerConfig:
    return McpServerConfig(name=name, url=url, **{"timeout_s": 30, **options})


@contextlib.asynccontextmanager
async def managing(*servers: McpServerConfig, **options: Any) -> AsyncIterator[McpManager]:
    manager = McpManager(servers, **{"retry_s": (0.05,), **options})
    await manager.start()
    try:
        yield manager
    finally:
        await manager.close()


def using(*names: str, tools: tuple[str, ...] | None = None) -> SessionConfig:
    return SessionConfig(features=Features(mcp=names), tools=tools)


async def records(manager: McpManager, *names: str) -> dict[str, ToolSpec]:
    """What a session that uses these servers is offered, by name."""
    offered = await manager.offer(using(*(names or manager.names())), None)
    assert offered is not None
    return {spec.name: spec for spec in offered.tools}


class Caller:
    """Calls tools as sessions, each with its own id, on one sandbox."""

    def __init__(self, manager: McpManager, sandbox: Sandbox) -> None:
        self.manager = manager
        self.sandbox = sandbox
        self._calls = 0

    async def __call__(
        self,
        name: str,
        /,
        *,
        session: str = "ses_a",
        budgets: Budgets | None = None,
        **args: JsonValue,
    ) -> ToolOutput:
        spec = (await records(self.manager))[name]
        return await self.run(spec, args, session=session, budgets=budgets)

    async def run(
        self,
        spec: ToolSpec,
        args: dict[str, JsonValue],
        *,
        session: str = "ses_a",
        budgets: Budgets | None = None,
    ) -> ToolOutput:
        self._calls += 1
        context = ToolContext(
            call_id=f"call_{self._calls}",
            sandbox=self.sandbox,
            budgets=budgets or Budgets(),
            session_id=session,
            tenant_id="tenant_1",
        )
        return await self.manager.tool(spec).run(args, context)


async def eventually(holds: Callable[[], Awaitable[bool]]) -> None:
    deadline = time.monotonic() + 30
    while not await holds():
        assert time.monotonic() < deadline, "the condition never became true"
        await asyncio.sleep(0.02)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
    return port


@contextlib.asynccontextmanager
async def serving(demo: Demo, port: int) -> AsyncIterator[str]:
    """The demo server over streamable HTTP on this port of the machine."""
    server = uvicorn.Server(
        uvicorn.Config(
            demo.app(),
            host="127.0.0.1",
            port=port,
            log_config=None,
            timeout_graceful_shutdown=1,
        )
    )
    task = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(30):
            while not server.started:
                assert not task.done(), "the demo server did not start"
                await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.should_exit = True
        await task

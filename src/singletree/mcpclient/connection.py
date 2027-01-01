"""One connection to an MCP server, through the official SDK.

The SDK's transport and session are context managers that have to be entered and left by the
same task. So each connection has a task of its own, which holds them open until the connection
is closed or has been at rest too long. Requests are made from whatever task needs them.

A caller that is cancelled while it waits for an answer leaves the connection usable: the SDK
tells the server to stop that request.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import sys
import time
from collections.abc import AsyncIterator, Callable

import httpx2
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.client.session import IncomingMessage, MessageHandlerFnT
from mcp.client.streamable_http import streamable_http_client
from mcp.types import Implementation, PaginatedRequestParams, Tool, ToolListChangedNotification

from singletree import __version__
from singletree.config import McpServerConfig
from singletree.protocols import SingletreeError

logger = logging.getLogger(__name__)

_CLIENT = Implementation(name="singletree", version=__version__)
_PING_S = 5.0  # for a server to say that it still lives
_CLOSE_S = 10.0  # for a server that is slow to let go
_MAX_PAGES = 20  # of one tool list, so that a list without end ends


class Connection:
    """One live connection. It starts to connect when it is made."""

    def __init__(
        self,
        config: McpServerConfig,
        *,
        on_list_changed: Callable[[], None],
        idle_stop_s: float | None = None,
    ) -> None:
        self.in_use = 0  # calls that hold it
        self.last_used = time.monotonic()
        self._config = config
        self._on_list_changed = on_list_changed
        self._idle_stop_s = idle_stop_s
        self._stop = asyncio.Event()
        self._closing = False
        self._ready: asyncio.Future[ClientSession] = asyncio.get_running_loop().create_future()
        self.task = asyncio.create_task(self._hold(), name=f"mcp:{config.name}")
        self.task.add_done_callback(self._ended)

    @property
    def open(self) -> bool:
        return not (self._closing or self.task.done())

    @property
    def connected(self) -> bool:
        return self._ready.done()

    async def session(self) -> ClientSession:
        """The session, once it is initialized. Raises what kept it from being made."""
        return await asyncio.shield(self._ready)

    async def answers(self) -> bool:
        """Whether the server still answers: asked before a connection that was at rest is used
        again, so that one which died or hangs is replaced."""
        try:
            session = await self.session()
            async with asyncio.timeout(_PING_S):
                await session.send_ping()
        except Exception as error:  # whatever the SDK raises for a connection that is no good
            logger.info(
                "a connection to an MCP server at rest no longer answers",
                extra={"server": self._config.name, "reason": reason(error)},
            )
            return False
        return True

    def stop(self) -> None:
        """Have the connection closed, without waiting for it."""
        self._closing = True
        self._stop.set()

    async def close(self) -> None:
        self.stop()
        if not self._ready.done():
            self.task.cancel()  # it is still connecting, and does not look at `_stop`
        done, _ = await asyncio.wait({self.task}, timeout=_CLOSE_S)
        if not done:
            self.task.cancel()
            await asyncio.wait({self.task})

    async def _hold(self) -> None:
        try:
            async with _session(self._config, self._heard) as session:
                async with asyncio.timeout(self._config.timeout_s):
                    await session.initialize()
                self._ready.set_result(session)
                await self._until_done()
        except Exception as error:  # an ExceptionGroup of the SDK's task groups included
            if not self._ready.done():
                self._ready.set_exception(error)  # whoever waits for the session is told
                return
            told = {"server": self._config.name, "reason": reason(error)}
            if self._closing:  # it is gone either way, as was asked
                logger.debug("closing a connection to an MCP server failed", extra=told)
            else:
                logger.warning("a connection to an MCP server broke off", extra=told)

    def _ended(self, task: asyncio.Task[None]) -> None:
        """A callback and no `finally`: a task cancelled before its first step runs none."""
        self._closing = True
        if not self._ready.done():
            self._ready.set_exception(SingletreeError("the connection was closed"))
        self._ready.exception()  # looked at: nobody may ever wait for it

    async def _until_done(self) -> None:
        """Until the connection is stopped, or no call has held it for `idle_stop_s`."""
        while True:
            left = self._idle_stop_s
            if left is not None and not self.in_use:
                left -= time.monotonic() - self.last_used
                if left <= 0:
                    self._closing = True  # before anything is awaited: nobody takes it now
                    return
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(left):
                    await self._stop.wait()
                    return

    async def _heard(self, message: IncomingMessage) -> None:
        if isinstance(message, ToolListChangedNotification):
            self._on_list_changed()


async def list_tools(config: McpServerConfig) -> list[Tool]:
    """A server's tools, asked through a connection made for the question and closed after it."""
    connection = Connection(config, on_list_changed=lambda: None)
    try:
        async with asyncio.timeout(config.timeout_s):
            session = await connection.session()
            tools: list[Tool] = []
            cursor: str | None = None
            for _ in range(_MAX_PAGES):
                page = await session.list_tools(
                    params=None if cursor is None else PaginatedRequestParams(cursor=cursor)
                )
                tools.extend(page.tools)
                cursor = page.next_cursor
                if cursor is None:
                    return tools
            raise SingletreeError(f"its list of tools has more than {_MAX_PAGES} pages")
    finally:
        await connection.close()


async def ping(config: McpServerConfig) -> None:
    """Raises unless the server answers a ping, asked through a connection made for the question
    and closed after it."""
    connection = Connection(config, on_list_changed=lambda: None)
    try:
        session = await connection.session()
        async with asyncio.timeout(_PING_S):
            await session.send_ping()
    finally:
        await connection.close()


def reason(error: BaseException) -> str:
    """An error of the SDK in one line: the first of what a group of them holds."""
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    text = str(error).splitlines()[0] if str(error) else ""
    return f"{type(error).__name__}: {text}"[:300] if text else type(error).__name__


@contextlib.asynccontextmanager
async def _session(
    config: McpServerConfig, heard: MessageHandlerFnT
) -> AsyncIterator[ClientSession]:
    """A session over the server's transport, not yet initialized. It declares none of the
    client's capabilities: tools are all that is used."""
    if config.command:
        # The command gets the SDK's few harmless variables and those the operator names.
        parameters = StdioServerParameters(
            command=config.command[0],
            args=list(config.command[1:]),
            env={name: _from_environment(name) for name in config.env},
        )
        async with (
            stdio_client(parameters, errlog=sys.__stderr__ or sys.stderr) as (read, write),
            ClientSession(
                read,
                write,
                message_handler=heard,
                client_info=_CLIENT,
                validate_tool_results=False,
            ) as session,
        ):
            yield session
        return
    assert config.url is not None
    headers = {header: _from_environment(name) for header, name in config.headers.items()}
    async with (
        httpx2.AsyncClient(
            headers=headers, timeout=httpx2.Timeout(config.timeout_s, read=None)
        ) as http,
        streamable_http_client(config.url, http_client=http, keep_open_on_network_error=True) as (
            read,
            write,
        ),
        ClientSession(
            read, write, message_handler=heard, client_info=_CLIENT, validate_tool_results=False
        ) as session,
    ):
        yield session


def _from_environment(name: str) -> str:
    value = os.environ.get(name, "").strip()  # a trailing newline is no part of a secret
    if not value:
        raise SingletreeError(f"the environment variable {name} is not set")
    return value

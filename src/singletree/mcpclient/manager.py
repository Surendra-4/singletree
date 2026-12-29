"""The MCP servers of a deployment: what each offers, and the connections calls go through.

A server's tool list is fetched when the process starts, through a connection closed right
after, and again when a connection says that the list has changed or a call through one fails.
A server that does not answer is asked again after pauses that grow.

A session has a connection of its own to each server it calls, made at its first call, so what
a server keeps it keeps for one session: a stdio server is a process per session. A server
marked `shared` has one connection for all sessions.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from mcp import ConnectionClosedError, MCPError, SessionNotFoundError
from pydantic import JsonValue, ValidationError

from singletree.config import McpServerConfig
from singletree.events import SessionConfig, ToolsOffered
from singletree.mcpclient.connection import Connection, list_tools, reason
from singletree.mcpclient.listing import Listing, Offered, pin, shortlist
from singletree.mcpclient.results import argument_problem, read_result
from singletree.metrics import Metrics
from singletree.protocols import SingletreeError, Tool, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import failure, within_budget

logger = logging.getLogger(__name__)

# Pauses before a server that does not answer is asked again; the last one repeats. The first is
# also the least time between two fetches of a list that a server keeps saying has changed.
_RETRY_S = (1.0, 2.0, 4.0, 8.0, 16.0, 32.0, 60.0)
_BUSY_WAIT_S = 10.0  # for one of a server's connections to come free
_REFUSAL_CHARS = 500  # of the message a server refuses a call with


class _Busy(Exception):
    """Every connection a server may have is in use."""


@dataclass(eq=False)
class _Server:
    config: McpServerConfig
    # why its tools are not offered, if they are not: "unreachable" or "pin_mismatch"
    problem: str | None = "unreachable"
    listing: Listing = field(default_factory=Listing)  # of the last list that was fetched
    asked: bool = False  # for its list, at least once
    connections: dict[str | None, Connection] = field(default_factory=dict)  # None: shared
    running: set[Connection] = field(default_factory=set)  # those that are not closed yet
    freed: asyncio.Event = field(default_factory=asyncio.Event)  # a call or a connection ended
    stale: asyncio.Event = field(default_factory=asyncio.Event)  # the list is to be fetched
    refresher: asyncio.Task[None] | None = None


class McpManager:
    """The engine's `ToolSource`. It holds nothing about a session but open connections."""

    def __init__(
        self,
        servers: Sequence[McpServerConfig],
        *,
        taken: Callable[[str], bool] = lambda name: False,
        metrics: Metrics | None = None,
        retry_s: Sequence[float] = _RETRY_S,
        busy_wait_s: float = _BUSY_WAIT_S,
    ) -> None:
        """`taken` says whether a tool that is not of an MCP server has a name already."""
        self._servers = {server.name: _Server(server) for server in servers}
        self._taken = taken
        self._metrics = metrics or Metrics()
        self._retry_s = retry_s
        self._busy_wait_s = busy_wait_s
        self._closed = False
        for name in self._servers:  # an alert on an increase misses a series that starts at 1
            self._metrics.mcp_connection_failures.labels(name)
            self._metrics.mcp_pin_mismatch.labels(name).set(0)

    async def start(self) -> None:
        """Fetch every server's list, then keep them fresh. A server that does not answer does
        not stop this. Two tools that would have one name do."""
        await asyncio.gather(*(self._fetch(server) for server in self._servers.values()))
        if clashes := self._clashes():
            raise SingletreeError(
                "two tools would have the same name:\n  "
                + "\n  ".join(clashes)
                + "\nLeave one out with the tools list of its MCP server, or rename the server."
            )
        for server in self._servers.values():
            server.refresher = asyncio.create_task(self._refresh(server))

    async def close(self) -> None:
        self._closed = True
        refreshers = [s.refresher for s in self._servers.values() if s.refresher is not None]
        for task in refreshers:
            task.cancel()
        if refreshers:
            await asyncio.wait(refreshers)
        running = [each for server in self._servers.values() for each in server.running]
        await asyncio.gather(*(connection.close() for connection in running))

    # ---- what the deployment offers

    def names(self) -> tuple[str, ...]:
        return tuple(self._servers)

    def offered(self, name: str) -> tuple[str, ...]:
        """The names a session of this server's would be offered now."""
        return tuple(
            tool.spec.name
            for server, tool in self._offerable().values()
            if server.config.name == name
        )

    async def check(self, name: str) -> None:
        """For the readiness answer. Raises while the server's tools are not offered."""
        problem = self._servers[name].problem
        if problem == "pin_mismatch":
            raise SingletreeError("its tools differ from the configured pin")
        if problem is not None:
            raise SingletreeError("it does not answer")

    # ---- the engine's side

    async def offer(self, config: SessionConfig, last: ToolsOffered | None) -> ToolsOffered | None:
        wanted = config.features.mcp
        if not wanted and last is None:
            return None  # nothing is asked for, and the log offers nothing that has to go
        offerable = self._offerable()
        specs: list[ToolSpec] = []
        unavailable: dict[str, str] = {}
        for name, server in self._servers.items():  # in the order of the configuration
            if name not in wanted:
                continue
            if server.problem is not None:
                unavailable[name] = server.problem
                continue
            specs.extend(
                tool.spec
                for owner, tool in offerable.values()
                if owner is server and (config.tools is None or tool.spec.name in config.tools)
            )
        for name in wanted:
            if name not in self._servers:
                unavailable[name] = "not_configured"
        return ToolsOffered(tools=tuple(specs), unavailable=unavailable)

    def tool(self, spec: ToolSpec) -> Tool:
        return _SourceTool(self, spec)

    async def end_session(self, session_id: str) -> None:
        held = [
            connection
            for server in self._servers.values()
            if (connection := server.connections.pop(session_id, None)) is not None
        ]
        await asyncio.gather(*(connection.close() for connection in held))

    async def call(self, name: str, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        """Run one call. The name comes from the log, so it is looked up in what the servers
        offer now."""
        found = self._found(name)
        if found is None:
            return failure(
                "unavailable",
                f"{name} is not offered any more, so it was not run. Go on without it.",
            )
        server, tool = found
        try:
            result = await self._checked_call(server, tool, args, ctx)
        except asyncio.CancelledError:
            self._count(server, "cancelled")
            raise
        self._count(server, "ok" if result.error is None else result.error.kind)
        return await within_budget(result, ctx)

    def _found(self, name: str) -> tuple[_Server, Offered] | None:
        """The server and tool that a name stands for, whether or not the server answers just
        now."""
        if (found := self._offerable().get(name)) is not None:
            return found
        return next(
            (
                (server, tool)
                for server in self._servers.values()
                for tool in server.listing.offered
                if tool.spec.name == name
            ),
            None,
        )

    async def _checked_call(
        self,
        server: _Server,
        tool: Offered,
        args: Mapping[str, JsonValue],
        ctx: ToolContext,
    ) -> ToolOutput:
        name, of = tool.spec.name, server.config.name
        if server.problem == "pin_mismatch":
            return failure(
                "unavailable",
                f"The tools of {of} changed after they were approved, so {name} was not run. "
                "Go on without it.",
            )
        try:
            problem = argument_problem(args, tool.schema)
        except Exception:  # whatever a schema from outside makes the library raise
            logger.warning("arguments could not be checked", extra={"tool": name}, exc_info=True)
            return failure(
                "invalid_arguments",
                f"The arguments of {name} could not be checked, so it was not run. "
                "Go on without it.",
            )
        if problem is not None:
            return failure("invalid_arguments", problem)
        return await self._send(server, tool, args, ctx)

    async def _send(
        self,
        server: _Server,
        tool: Offered,
        args: Mapping[str, JsonValue],
        ctx: ToolContext,
    ) -> ToolOutput:
        name, of = tool.spec.name, server.config.name
        key = None if server.config.shared else ctx.session_id
        limit = min(server.config.timeout_s, ctx.budgets.tool_timeout_s)
        connection: Connection | None = None
        sent = False  # from then on the call may have had its effect
        try:
            async with asyncio.timeout(limit):
                connection = await self._connection(server, key)
                session = await connection.session()
                sent = True
                answer = await session.call_tool(tool.tool, dict(args))
            return read_result(name, answer)
        except _Busy:
            return failure(
                "busy",
                f"{of} is in use by too many sessions, so {name} was not run. "
                "Try it again shortly.",
            )
        except TimeoutError:
            if not sent:
                if connection is not None:
                    server.stale.set()  # it is slow to connect to: ask whether it is still there
                return _not_run(name, of)
            return failure(
                "timeout",
                f"{name} did not answer within {limit:g} s and was cancelled. "
                "Ask for less, or go on without it.",
            )
        except (ConnectionClosedError, SessionNotFoundError) as error:
            self._broken(server, key, connection, error)
            return _broke(name, of) if sent else _not_run(name, of)
        except MCPError as error:  # the server answered, with an error
            if not sent:
                self._broken(server, key, connection, error)
                return _not_run(name, of)
            message = " ".join(error.message.split())[:_REFUSAL_CHARS].rstrip(".")
            return failure(
                "tool_error",
                f"{of} refused {name}: {message}. Change the call or use another tool.",
            )
        except ValidationError:
            logger.warning("an MCP server's answer could not be read", extra={"tool": name})
            return failure(
                "tool_error",
                f"{of} sent an answer to {name} that cannot be read. Go on without it.",
            )
        except Exception as error:  # the transports raise many kinds
            self._broken(server, key, connection, error)
            return _broke(name, of) if sent else _not_run(name, of)
        finally:
            if connection is not None:
                connection.in_use -= 1
                connection.last_used = time.monotonic()
                server.freed.set()

    # ---- connections

    async def _connection(self, server: _Server, key: str | None) -> Connection:
        """The connection to call through, held for the caller: the live one of this key, or a
        new one. With `max_running` open, the one at rest longest is closed to make room; while
        all are in use the call waits a little, and then gives up."""
        deadline = time.monotonic() + self._busy_wait_s
        while True:
            held = server.connections.get(key)
            if held is not None:
                if held.open and (
                    held.in_use or not held.connected or await self._still_answers(held)
                ):
                    held.in_use += 1
                    return held
                self._drop(server, key, held)
                continue
            if len(server.running) < server.config.max_running:
                held = server.connections[key] = self._open(server)
                held.in_use += 1
                return held
            resting = [(k, c) for k, c in server.connections.items() if not c.in_use]
            if resting:
                oldest_key, oldest = min(resting, key=lambda item: item[1].last_used)
                self._drop(server, oldest_key, oldest)
                await oldest.close()
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                raise _Busy
            server.freed.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(left):
                    await server.freed.wait()

    async def _still_answers(self, connection: Connection) -> bool:
        connection.last_used = time.monotonic()  # it is not closed as idle while it is asked
        return await connection.answers() and connection.open

    def _open(self, server: _Server) -> Connection:
        if self._closed:
            raise SingletreeError("the server is stopping")
        connection = Connection(
            server.config,
            on_list_changed=server.stale.set,
            idle_stop_s=server.config.idle_stop_s,
        )
        server.running.add(connection)
        connection.task.add_done_callback(lambda _: self._ended(server, connection))
        return connection

    def _ended(self, server: _Server, connection: Connection) -> None:
        server.running.discard(connection)
        for key, held in list(server.connections.items()):
            if held is connection:
                del server.connections[key]
        server.freed.set()

    def _drop(self, server: _Server, key: str | None, connection: Connection) -> None:
        if server.connections.get(key) is connection:
            del server.connections[key]
        connection.stop()

    def _broken(
        self,
        server: _Server,
        key: str | None,
        connection: Connection | None,
        error: Exception,
    ) -> None:
        """A connection that could not be made or did not last. It is not used again, and the
        server is asked whether it is still there."""
        if connection is not None:
            self._drop(server, key, connection)
        self._metrics.mcp_connection_failures.labels(server.config.name).inc()
        logger.warning(
            "a connection to an MCP server failed",
            extra={"server": server.config.name, "reason": reason(error)},
        )
        server.stale.set()

    # ---- tool lists

    async def _refresh(self, server: _Server) -> None:
        failed = 0
        while True:
            if server.problem == "unreachable":
                pause = self._retry_s[min(failed, len(self._retry_s) - 1)]
                failed += 1
            else:
                failed = 0
                await server.stale.wait()
                pause = self._retry_s[0]
            await asyncio.sleep(pause)
            server.stale.clear()
            await self._fetch(server)

    async def _fetch(self, server: _Server) -> None:
        name = server.config.name
        first, server.asked = not server.asked, True
        try:
            tools = await list_tools(server.config)
            listing, digest = shortlist(server.config, tools), pin(tools)
        except Exception as error:  # the transports, and a list from outside, raise many kinds
            self._metrics.mcp_connection_failures.labels(name).inc()
            if first or server.problem != "unreachable":
                logger.warning(
                    "an MCP server does not answer; its tools are not offered",
                    extra={"server": name, "reason": reason(error)},
                )
            server.problem = "unreachable"
            return
        wrong = server.config.pin is not None and digest != server.config.pin
        if wrong and server.problem != "pin_mismatch":
            logger.warning(
                "the tools of an MCP server differ from its pin; they are not offered",
                extra={"server": name, "pin": digest},
            )
        elif server.problem == "unreachable" and not first:
            logger.info("an MCP server answers again", extra={"server": name})
        if listing.left_out and listing.left_out != server.listing.left_out:
            left_out = "; ".join(f"{tool}: {why}" for tool, why in listing.left_out)
            logger.info(
                "tools of an MCP server are left out", extra={"server": name, "tools": left_out}
            )
        server.problem = "pin_mismatch" if wrong else None
        server.listing = listing
        self._metrics.mcp_pin_mismatch.labels(name).set(wrong)
        if server.refresher is not None:  # at start a clash is an error instead
            for clash in self._clashes():
                logger.warning("two tools would have one name", extra={"clash": clash})

    def _offerable(self) -> dict[str, tuple[_Server, Offered]]:
        """By name, the tools the servers offer now. Of two that would have one name, that of the
        server configured first."""
        tools: dict[str, tuple[_Server, Offered]] = {}
        for server in self._servers.values():
            if server.problem is None:
                for tool in server.listing.offered:
                    if not self._taken(tool.spec.name):
                        tools.setdefault(tool.spec.name, (server, tool))
        return tools

    def _clashes(self) -> list[str]:
        holders: dict[str, str] = {}
        clashes = []
        for server in self._servers.values():
            if server.problem is not None:
                continue
            for tool in server.listing.offered:
                name = tool.spec.name
                holder = f"the tool {tool.tool!r} of the MCP server {server.config.name}"
                if self._taken(name):
                    clashes.append(f"{name}: a tool of Singletree itself and {holder}")
                elif name in holders:
                    clashes.append(f"{name}: {holders[name]} and {holder}")
                else:
                    holders[name] = holder
        return clashes

    def _count(self, server: _Server, outcome: str) -> None:
        self._metrics.mcp_calls.labels(server.config.name, outcome).inc()


class _SourceTool:
    """A tool made from a spec in the log, run through the manager."""

    def __init__(self, manager: McpManager, spec: ToolSpec) -> None:
        self.spec = spec
        self._manager = manager

    async def run(self, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        return await self._manager.call(self.spec.name, args, ctx)


def _not_run(name: str, server: str) -> ToolOutput:
    return failure(
        "unavailable",
        f"{server} is not available, so {name} was not run. Go on without it or try again later.",
    )


def _broke(name: str, server: str) -> ToolOutput:
    return failure(
        "unavailable",
        f"The connection to {server} broke while {name} ran, so it may or may not have taken "
        "effect. Check before you call it again.",
    )

"""What `singletree mcp list` prints: each server asked for its tools, and what a model would
be shown of them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence

from mcp.types import Tool

from singletree.actions.prompt import catalogue_line
from singletree.config import McpServerConfig
from singletree.mcpclient.connection import list_tools, reason
from singletree.mcpclient.listing import pin, shortlist
from singletree.state import mcp_spec


async def report_servers(
    servers: Sequence[McpServerConfig], *, taken: Callable[[str], bool]
) -> tuple[str, bool]:
    """The report, and whether every server answers, matches its pin and has no tool whose
    name is taken."""
    if not servers:
        return "no MCP server is configured\n", True
    answers = await asyncio.gather(*map(list_tools, servers), return_exceptions=True)
    lines: list[str] = []
    well = True
    names: dict[str, str] = {}  # offered name -> the server that has it
    for server, tools in zip(servers, answers, strict=True):
        transport = "stdio" if server.command else "streamable HTTP"
        lines.append(f"{server.name} ({transport})")
        if isinstance(tools, BaseException):
            well = False
            lines.append(f"  does not answer: {reason(tools)}")
        else:
            well = _report_tools(lines, server, tools, taken, names) and well
    return "\n".join(lines) + "\n", well


def _report_tools(
    lines: list[str],
    server: McpServerConfig,
    tools: Sequence[Tool],
    taken: Callable[[str], bool],
    names: dict[str, str],
) -> bool:
    listing = shortlist(server, tools)
    digest = pin(tools)
    wrong = server.pin is not None and digest != server.pin
    lines.append(f"  pin: {digest}")
    if server.pin is None:
        lines.append("  no pin is configured")
    elif wrong:
        lines.append(f"  DIFFERS from the configured pin {server.pin}: no tool is offered")
    else:
        lines.append("  matches the configured pin")
    well = not wrong
    total = 0
    for tool in listing.offered:
        chars = len(catalogue_line(mcp_spec(tool))) + 1  # and the line break
        total += chars
        line = f"  offered   {tool.name} ({tool.tool!r}), {chars} characters"
        if not wrong and (taken(tool.name) or tool.name in names):
            well = False
            holder = names.get(tool.name, "a tool of Singletree itself")
            line += f"; its name is taken by {holder}"
        names.setdefault(tool.name, f"the server {server.name}")
        lines.append(line)
    lines.extend(f"  left out  {name!r}: {why}" for name, why in listing.left_out)
    lines.append(f"  {len(listing.offered)} offered, {total} characters of the prompt")
    return well

"""What `singletree mcp list` prints: each server asked for its tools, and what a model would
be shown of them."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence

from mcp.types import Tool
from pydantic import JsonValue

from singletree.actions.prompt import catalogue_line
from singletree.config import McpServerConfig
from singletree.mcpclient.connection import list_tools, reason
from singletree.mcpclient.listing import pin, shortlist


_UNDER = " " * 12  # what a model is told of a tool stands under the tool's name


async def report_servers(
    servers: Sequence[McpServerConfig], *, taken: Callable[[str], bool], schemas: bool = False
) -> tuple[str, bool]:
    """The report, and whether every server answers, matches its pin and has no tool whose
    name is taken. With `schemas` each offered tool's argument schema is printed too."""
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
            well = _report_tools(lines, server, tools, taken, names, schemas) and well
    return "\n".join(lines) + "\n", well


def _report_tools(
    lines: list[str],
    server: McpServerConfig,
    tools: Sequence[Tool],
    taken: Callable[[str], bool],
    names: dict[str, str],
    schemas: bool,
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
        name = tool.spec.name
        chars = len(catalogue_line(tool.spec)) + 1  # and the line break
        total += chars
        line = f"  offered   {name} ({tool.tool!r}), {chars} characters"
        if not wrong and (taken(name) or name in names):
            well = False
            holder = names.get(name, "a tool of Singletree itself")
            line += f"; its name is taken by {holder}"
        names.setdefault(name, f"the server {server.name}")
        lines.append(line)
        lines.append(_UNDER + (tool.spec.description or "(no description)"))
        if schemas:
            lines.append(_UNDER + _compact(tool.spec.parameters))
    lines.extend(f"  left out  {name!r}: {why}" for name, why in listing.left_out)
    lines.append(f"  {len(listing.offered)} offered, {total} characters of the prompt")
    return well


def _compact(schema: dict[str, JsonValue]) -> str:
    """The schema as compact JSON, its keys in the order the model is shown them. A character
    that does not show is written as an escape: this is read to find what a server says."""
    text = json.dumps(schema, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "".join(c if c.isprintable() else json.dumps(c)[1:-1] for c in text)

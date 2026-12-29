"""A small MCP server for the tests, made with the SDK's server side.

Run as a script it serves over its standard input and output; `app()` is the same server over
streamable HTTP. Its flags change what it lists, so that a test can change a server's mind.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import time
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.stdio import stdio_server

_TEXT: dict[str, Any] = {
    "type": "object",
    "properties": {"text": {"type": "string", "description": "What to say."}},
    "required": ["text"],
    "additionalProperties": False,
}
_NOTHING: dict[str, Any] = {"type": "object", "properties": {}, "additionalProperties": False}
_PNG = "iVBORw0KGgo="


def _tool(
    name: str,
    description: str,
    schema: dict[str, Any] = _NOTHING,
    *,
    reads: bool = False,
) -> types.Tool:
    hints = types.ToolAnnotations(read_only_hint=True) if reads else None
    return types.Tool(name=name, description=description, input_schema=schema, annotations=hints)


class Demo:
    """The server's tools and what they remember: one per server process."""

    def __init__(
        self,
        *,
        variant: str = "Say the text back.",
        extra: str | None = None,
        grown: Path | None = None,
    ) -> None:
        self.notes: Counter[str | None] = Counter()  # by MCP session; None over stdio
        self.cancelled = 0
        self.grown = grown  # once this file exists the list has one tool more, in every process
        self.tools = [
            _tool("echo", variant, _TEXT, reads=True),
            _tool(
                "sum",
                "Add two numbers.",
                {
                    "type": "object",
                    "properties": {"a": {"$ref": "#/$defs/n"}, "b": {"$ref": "#/$defs/n"}},
                    "required": ["a", "b"],
                    "$defs": {"n": {"type": "integer", "minimum": 0}},
                },
                reads=True,
            ),
            _tool("note", "Remember a note and count the notes."),
            _tool("whoami", "The process id of the server.", reads=True),
            _tool(
                "sleep",
                "Wait for some seconds.",
                {"type": "object", "properties": {"seconds": {"type": "number"}}},
            ),
            _tool("cancelled", "How many calls were cancelled.", reads=True),
            _tool("die", "End the server's process."),
            _tool("fail", "Fail."),
            _tool("picture", "Answer with things that are not text.", reads=True),
            _tool("seen", "A header or environment variable the server was given.", _TEXT),
            _tool("grow", "Add a tool to the list."),
            *([_tool(extra, "One more tool.")] if extra else []),
        ]
        self.server: Server[Any] = Server("demo", on_list_tools=self._list, on_call_tool=self._call)

    async def _list(
        self, ctx: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        # Two pages, so that a client has to follow the cursor.
        tools = [*self.tools]
        if self.grown is not None and self.grown.exists():
            tools.append(_tool("fresh", "A new tool."))
        if params is None or params.cursor is None:
            return types.ListToolsResult(tools=tools[:4], next_cursor="more")
        return types.ListToolsResult(tools=tools[4:])

    async def _call(
        self, ctx: ServerRequestContext[Any], params: types.CallToolRequestParams
    ) -> types.CallToolResult:
        args = params.arguments or {}
        caller = None if ctx.request is None else ctx.request.headers.get("mcp-session-id")
        match params.name:
            case "echo":
                return _text(args["text"])
            case "sum":
                return types.CallToolResult(
                    content=[], structured_content={"sum": args["a"] + args["b"]}
                )
            case "note":
                self.notes[caller] += 1
                return _text(f"notes: {self.notes[caller]}")
            case "whoami":
                return _text(str(os.getpid()))
            case "sleep":
                try:
                    await asyncio.sleep(args.get("seconds", 60))
                except asyncio.CancelledError:
                    self.cancelled += 1
                    raise
                return _text("slept")
            case "cancelled":
                return _text(str(self.cancelled))
            case "die":
                os._exit(1)
            case "fail":
                return types.CallToolResult(content=_text("No such record.").content, is_error=True)
            case "picture":
                return types.CallToolResult(
                    content=[
                        types.TextContent(type="text", text="Here."),
                        types.ImageContent(type="image", data=_PNG, mime_type="image/png"),
                        types.AudioContent(type="audio", data=_PNG, mime_type="audio/wav"),
                        types.EmbeddedResource(
                            type="resource",
                            resource=types.TextResourceContents(uri="file:///a", text="a"),
                        ),
                        types.ResourceLink(type="resource_link", uri="file:///b", name="b"),
                    ]
                )
            case "seen":
                name = args["text"]
                if ctx.request is not None:
                    return _text(ctx.request.headers.get(name, "(not sent)"))
                return _text(os.environ.get(name, "(not set)"))
            case "grow":
                assert self.grown is not None
                self.grown.touch()
                await ctx.session.send_tool_list_changed()
                return _text("grown")
        return types.CallToolResult(content=_text("No such tool.").content, is_error=True)

    async def run_stdio(self) -> None:
        options = self.server.create_initialization_options(NotificationOptions(tools_changed=True))
        async with stdio_server() as (read, write):
            await self.server.run(read, write, options)

    def app(self) -> Any:
        return self.server.streamable_http_app(host="127.0.0.1")


def _text(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)])


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--variant", default="Say the text back.")
    parser.add_argument("--extra", help="the name of one more tool")
    parser.add_argument("--grown", type=Path, help="the file that `grow` makes")
    parser.add_argument("--require", type=Path, help="exit at once unless this file exists")
    parser.add_argument("--hang", type=Path, help="answer nothing while this file exists")
    args = parser.parse_args(argv)
    if args.require is not None and not args.require.exists():
        raise SystemExit("not ready")
    while args.hang is not None and args.hang.exists():
        time.sleep(0.05)
    anyio.run(Demo(variant=args.variant, extra=args.extra, grown=args.grown).run_stdio)


if __name__ == "__main__":
    main()

"""Helpers shared by the tool tests."""

from __future__ import annotations

from pydantic import JsonValue

from singletree.protocols import ToolContext, ToolOutput
from singletree.tools import builtin_registry


async def call(ctx: ToolContext, name: str, **args: JsonValue) -> ToolOutput:
    """Run a built-in tool the way the engine does: by name, with JSON arguments."""
    tool = builtin_registry().get(name)
    assert tool is not None
    return await tool.run(args, ctx)


def refs(output: ToolOutput) -> list[tuple[str, str]]:
    return [(ref.kind, ref.value) for ref in output.refs]

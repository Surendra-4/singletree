"""The `delegate` tool: what the model is shown of sub-agents, and what becomes of an answer.

The engine carries a delegation out itself, as a conversation in the session's log. What is left
for the tool is the end of it: the sub-agent's answer is the call's result, cut to the output
budget like any other.
"""

from __future__ import annotations

from singletree.protocols import DELEGATE_TOOL, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import Args, BuiltinTool


class DelegateArgs(Args):
    task: str


async def _answer(args: DelegateArgs, ctx: ToolContext) -> ToolOutput:
    return ToolOutput(ok=True, output=ctx.answer)


DELEGATE = BuiltinTool(
    ToolSpec(
        name=DELEGATE_TOOL,
        description=(
            "Hand one part of the task to a helper with a fresh context. It sees only `task`: "
            "name the files and the goal. You get back its answer."
        ),
        parameters={
            "type": "object",
            "properties": {"task": {"type": "string", "description": "What to do, in full."}},
            "required": ["task"],
            "additionalProperties": False,
        },
    ),
    DelegateArgs,
    _answer,
)

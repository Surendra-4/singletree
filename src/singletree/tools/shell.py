"""The run tool: a shell command in the sandbox."""

from __future__ import annotations

from pydantic import Field

from singletree.protocols import ExecResult, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import Args, BuiltinTool, failure


class RunArgs(Args):
    command: str = Field(min_length=1)
    timeout_s: float | None = Field(default=None, gt=0)


def _streams(result: ExecResult) -> str:
    """Stdout as it is, then stderr under a marker if there is any."""
    parts = []
    if result.stdout:
        parts.append(result.stdout.rstrip("\n"))
    if result.stderr:
        parts.append("--- stderr ---\n" + result.stderr.rstrip("\n"))
    return "\n".join(parts)


async def _run(args: RunArgs, ctx: ToolContext) -> ToolOutput:
    longest = ctx.budgets.tool_timeout_s
    timeout_s = min(args.timeout_s or longest, longest)
    result = await ctx.sandbox.exec(args.command, timeout_s=timeout_s)
    streams = _streams(result)
    if result.timed_out:
        return failure(
            "timeout",
            f"The command ran longer than {timeout_s:g} s and was killed. Run something "
            f"shorter, or set timeout_s (at most {longest:g}).",
            detail=streams,
        )
    if result.exit_code is None:
        return failure(
            "killed",
            "The command was killed before it finished. It may have run out of memory.",
            detail=streams,
        )
    if result.exit_code != 0:
        return failure(
            "exit_code", f"The command exited with code {result.exit_code}.", detail=streams
        )
    return ToolOutput(ok=True, output=f"exit code 0\n{streams}".rstrip("\n"))


RUN = BuiltinTool(
    ToolSpec(
        name="run",
        description=(
            "Run a shell command in the workspace. Returns how it ended, then stdout, then stderr."
        ),
        parameters={
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to run."},
                "timeout_s": {
                    "type": ["number", "null"],
                    "description": "Seconds before the command is killed. Default: the limit.",
                    "exclusiveMinimum": 0,
                    "default": None,
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
        mutating=True,
        idempotent=False,
    ),
    RunArgs,
    _run,
)

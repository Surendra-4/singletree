"""What the built-in tools share: argument checking, failures as results, the output budget.

Everything a tool says is read by a small model, so each failure is one or two short sentences:
what was wrong, then what to do next.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence, Set

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from singletree.events import ErrorInfo, Ref, SessionConfig
from singletree.protocols import (
    HARNESS_DIR,
    SandboxError,
    Tool,
    ToolContext,
    ToolOutput,
    ToolSpec,
)
from singletree.sandbox import Refused, normalize

_NOTE_ROOM = 200  # characters of the budget kept for the note between head and tail
_UNSAFE_IN_FILE_NAME = re.compile(r"[^A-Za-z0-9_-]")


class Args(BaseModel):
    """Base of every tool's arguments. Unknown names are an error the model is told about."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolFailure(Exception):
    """Raised inside a tool to end the call with a failure the model can act on."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


def failure(kind: str, message: str, *, detail: str = "") -> ToolOutput:
    """A failed result.

    The model is shown `output` and not the error, so the output starts with the message;
    `detail` (a failed command's streams) follows it.
    """
    output = f"{message}\n{detail}" if detail else message
    return ToolOutput(ok=False, output=output, error=ErrorInfo(kind=kind, message=message))


def one_string(name: str, description: str) -> dict[str, JsonValue]:
    """The parameters of a tool that takes one string."""
    return {
        "type": "object",
        "properties": {name: {"type": "string", "description": description}},
        "required": [name],
        "additionalProperties": False,
    }


def workspace_path(path: str) -> str:
    """A path argument in its one workspace-relative spelling, as used in references."""
    try:
        return normalize(path)
    except Refused as refusal:
        raise ToolFailure("path_refused", str(refusal)) from None


def in_harness_dir(relative: str) -> bool:
    return relative == HARNESS_DIR or relative.startswith(HARNESS_DIR + "/")


def writable_path(path: str) -> str:
    relative = workspace_path(path)
    if in_harness_dir(relative):
        raise ToolFailure(
            "denied",
            f"{HARNESS_DIR}/ belongs to the harness and cannot be changed. Use another path.",
        )
    return relative


class BuiltinTool[A: Args]:
    """A tool as the engine sees it: a spec plus `run`, which never raises for a model's mistake."""

    def __init__(
        self,
        spec: ToolSpec,
        args: type[A],
        handler: Callable[[A, ToolContext], Awaitable[ToolOutput]],
    ) -> None:
        self.spec = spec
        self.args = args
        self._handler = handler

    async def run(self, args: Mapping[str, JsonValue], ctx: ToolContext) -> ToolOutput:
        try:
            parsed = self.args.model_validate(dict(args))
            result = await self._handler(parsed, ctx)
        except ValidationError as error:
            return failure("invalid_arguments", _explain(error, self.args))
        except ToolFailure as failed:
            return failure(failed.kind, failed.message)
        except SandboxError as refused:
            return failure("refused", str(refused))
        return await within_budget(result, ctx)


class BuiltinRegistry:
    """Every tool the server has of its own. The tools it starts with are the built-in ones,
    which every session is given. The ones added later are offered to the sessions whose
    configuration asks for them: each tool a model is shown takes room in a small context
    window."""

    def __init__(self, tools: Sequence[Tool]) -> None:
        self._tools = {tool.spec.name: tool for tool in tools}
        self._asked_for: dict[str, Callable[[SessionConfig], bool]] = {}

    def add(self, tools: Sequence[Tool], asked_for: Callable[[SessionConfig], bool]) -> None:
        """Tools for the sessions that `asked_for` accepts, listed after the tools before them."""
        for tool in tools:
            if tool.spec.name in self._tools:
                raise ValueError(f"two tools are named {tool.spec.name}")
            self._tools[tool.spec.name] = tool
            self._asked_for[tool.spec.name] = asked_for

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def writes_workspace(self, name: str, offered: Set[str]) -> bool:
        tool = self._tools.get(name)
        if tool is None:
            return name not in offered
        return name not in self._asked_for and tool.spec.mutating

    def specs(self, config: SessionConfig) -> list[ToolSpec]:
        return [spec for spec in self._listed(config) if spec.name not in self._asked_for]

    def added(self, config: SessionConfig) -> list[ToolSpec]:
        return [
            spec
            for spec in self._listed(config)
            if spec.name in self._asked_for and self._asked_for[spec.name](config)
        ]

    def _listed(self, config: SessionConfig) -> list[ToolSpec]:
        """The specs `config.tools` leaves, always in registration order, whatever its own."""
        return [
            tool.spec
            for name, tool in self._tools.items()
            if config.tools is None or name in config.tools
        ]


def _explain(error: ValidationError, args: type[Args]) -> str:
    sentences = []
    for problem in error.errors()[:2]:
        name = ".".join(str(part) for part in problem["loc"])
        if problem["type"] == "missing":
            sentences.append(f"The argument '{name}' is required.")
        elif problem["type"] == "extra_forbidden":
            known = ", ".join(args.model_fields)
            sentences.append(f"There is no argument '{name}'. The arguments are: {known}.")
        else:
            sentences.append(f"The argument '{name}' is not valid: {problem['msg']}.")
    return " ".join(sentences)


async def within_budget(result: ToolOutput, ctx: ToolContext) -> ToolOutput:
    """Cut an output that is over the budget to its head and tail, saving all of it to a file."""
    output = result.output
    limit = ctx.budgets.max_tool_output_chars
    if len(output) <= limit:
        return result
    name = _UNSAFE_IN_FILE_NAME.sub("_", ctx.call_id)[:80]
    path = f"{HARNESS_DIR}/outputs/{name}.txt"
    saved: str | None = path
    where = f"the full output is in {path}"
    try:
        await ctx.sandbox.write_file(path, output.encode())
    except SandboxError as refused:
        saved = None
        where = f"the full output could not be saved ({refused})"
    head = max(limit - _NOTE_ROOM, 0) // 2
    tail_start = len(output) - head
    note = f"\n[... {tail_start - head} characters left out; {where} ...]\n"
    return ToolOutput(
        ok=result.ok,
        output=output[:head] + note + output[tail_start:],
        error=result.error,
        refs=(*result.refs, Ref(kind="file", value=saved)) if saved else result.refs,
        truncated=True,
        full_output_path=saved,
    )

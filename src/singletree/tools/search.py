"""The search tool: a regular-expression search of file contents, run inside the sandbox."""

from __future__ import annotations

import shlex
from typing import NamedTuple

from pydantic import Field

from singletree.events import Ref
from singletree.protocols import HARNESS_DIR, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import Args, BuiltinTool, ToolFailure, workspace_path

_SKIPPED_DIRS = (".git", "node_modules", HARNESS_DIR)
_TEXT_LIMIT = 240  # characters of a matching line that are shown


class SearchArgs(Args):
    pattern: str = Field(min_length=1)
    path: str = "."
    glob: str | None = None
    max_results: int = Field(default=50, ge=1)


class _Match(NamedTuple):
    path: str
    line: int
    text: str


def _command(pattern: str, path: str, glob: str | None) -> str:
    """One shell line that searches with ripgrep, or with grep where ripgrep is not installed.

    Both skip the same directories, binary files and links, and print `path NUL line:text`.
    """
    ripgrep = ["rg", "--null", "--with-filename", "--line-number", "--no-heading"]
    ripgrep += ["--color", "never", "--no-ignore", "--hidden", "--sort", "path"]
    grep = ["grep", "--null", "-rHnIE"]
    for skipped in _SKIPPED_DIRS:
        ripgrep += ["--glob", f"!{skipped}/"]
        grep.append(f"--exclude-dir={skipped}")
    if glob is not None:
        ripgrep += ["--glob", glob]
        grep.append(f"--include={glob}")
    target = ["-e", pattern, "--", path]
    return (
        "if command -v rg >/dev/null 2>&1; "
        f"then {shlex.join(ripgrep + target)}; else {shlex.join(grep + target)}; fi"
    )


def _parse(stdout: str) -> list[_Match]:
    """The matches in the command's output; lines of any other shape are ignored."""
    matches = []
    for row in stdout.split("\n"):
        path, _, rest = row.partition("\0")
        number, _, text = rest.partition(":")
        if number.isdigit():
            matches.append(_Match(path.removeprefix("./"), int(number), text.rstrip("\r")))
    return sorted(matches)


async def _search(args: SearchArgs, ctx: ToolContext) -> ToolOutput:
    path = workspace_path(args.path)
    if await ctx.sandbox.stat(path) is None:
        raise ToolFailure("not_found", f"{path} does not exist. Use list_files to see what exists.")
    timeout_s = ctx.budgets.tool_timeout_s
    result = await ctx.sandbox.exec(_command(args.pattern, path, args.glob), timeout_s=timeout_s)
    matches = _parse(result.stdout)
    if result.timed_out:
        raise ToolFailure(
            "timeout",
            f"The search took longer than {timeout_s:g} s. Search a smaller path or use glob.",
        )
    if not matches and result.exit_code == 1:
        return ToolOutput(ok=True, output="No matches.")
    reason = (result.stderr.strip().splitlines() or ["no reason given"])[-1][:_TEXT_LIMIT]
    if not matches:
        raise ToolFailure(
            "search_failed",
            f"The search failed: {reason}. Check that the pattern is a valid regular expression.",
        )
    shown = matches[: args.max_results]
    lines = [f"{match.path}:{match.line}: {match.text[:_TEXT_LIMIT]}" for match in shown]
    if len(matches) > len(shown) or result.truncated:
        # The command's output was cut too when `truncated`, so the real total is not known.
        found = f"{len(shown)}" if result.truncated else f"{len(shown)} of {len(matches)}"
        lines.append(
            f"[The first {found} matches; there are more. "
            "Narrow the pattern, the path or the glob to see the rest.]"
        )
    else:
        lines.append(f"[{len(shown)} matches]")
    if result.exit_code not in (0, 1):
        # Matches were printed and the command still failed: part of the tree went unsearched.
        lines.append(f"[The search did not cover every file: {reason}]")
    files = dict.fromkeys(match.path for match in shown)
    return ToolOutput(
        ok=True,
        output="\n".join(lines),
        refs=tuple(Ref(kind="file", value=file) for file in files),
    )


SEARCH = BuiltinTool(
    ToolSpec(
        name="search",
        description=(
            "Search file contents with a regular expression. Each match comes as path:line: text."
        ),
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regular expression to look for."},
                "path": {
                    "type": "string",
                    "description": "File or directory to search.",
                    "default": ".",
                },
                "glob": {
                    "type": ["string", "null"],
                    "description": "Only search files whose name matches, such as *.py.",
                    "default": None,
                },
                "max_results": {
                    "type": "integer",
                    "description": "The most matches to return.",
                    "minimum": 1,
                    "default": 50,
                },
            },
            "required": ["pattern"],
            "additionalProperties": False,
        },
    ),
    SearchArgs,
    _search,
)

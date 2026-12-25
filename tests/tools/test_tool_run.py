"""run: a shell command, reported compactly, with timeouts marked."""

from __future__ import annotations

import dataclasses
from pathlib import Path

from tool_support import call

from singletree.events import Budgets
from singletree.protocols import ToolContext


async def test_a_command_that_succeeds_reports_exit_code_and_stdout(
    ctx: ToolContext, workspace: Path
) -> None:
    result = await call(ctx, "run", command="echo hello > out.txt && cat out.txt && pwd")

    assert result.ok
    assert result.error is None
    assert result.output == f"exit code 0\nhello\n{workspace}"
    assert result.refs == ()


async def test_stderr_comes_after_stdout_under_a_marker(ctx: ToolContext) -> None:
    result = await call(ctx, "run", command="echo out; echo warn >&2")

    assert result.ok
    assert result.output == "exit code 0\nout\n--- stderr ---\nwarn"


async def test_a_silent_command_reports_only_its_exit_code(ctx: ToolContext) -> None:
    result = await call(ctx, "run", command="true")

    assert result.output == "exit code 0"


async def test_a_failing_command_is_a_failure_that_still_shows_its_output(
    ctx: ToolContext,
) -> None:
    result = await call(ctx, "run", command="echo partial; echo broke >&2; exit 7")

    assert not result.ok
    assert result.error is not None
    assert (result.error.kind, result.error.message) == (
        "exit_code",
        "The command exited with code 7.",
    )
    assert result.output == "The command exited with code 7.\npartial\n--- stderr ---\nbroke"


async def test_the_default_timeout_is_the_budget_and_a_timeout_is_marked(
    ctx: ToolContext,
) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(tool_timeout_s=0.5))

    result = await call(ctx, "run", command="echo before; sleep 60; echo after")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "timeout"
    assert result.error.message == (
        "The command ran longer than 0.5 s and was killed. "
        "Run something shorter, or set timeout_s (at most 0.5)."
    )
    assert result.output == result.error.message + "\nbefore"


async def test_timeout_s_shortens_the_wait_but_cannot_exceed_the_budget(
    ctx: ToolContext,
) -> None:
    shorter = await call(ctx, "run", command="sleep 60", timeout_s=0.3)
    capped = dataclasses.replace(ctx, budgets=Budgets(tool_timeout_s=0.4))
    longer = await call(capped, "run", command="sleep 60", timeout_s=3600)
    as_text = await call(ctx, "run", command="sleep 60", timeout_s="0.3")

    assert shorter.output.startswith("The command ran longer than 0.3 s and was killed.")
    assert shorter.output.endswith("or set timeout_s (at most 120).")
    assert longer.output.startswith("The command ran longer than 0.4 s and was killed.")
    assert as_text.output == shorter.output


async def test_a_killed_command_is_reported_as_killed(ctx: ToolContext) -> None:
    result = await call(ctx, "run", command="echo before; kill -9 $$")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "killed"
    assert result.output == (
        "The command was killed before it finished. It may have run out of memory.\nbefore"
    )


async def test_invalid_arguments_are_refused(ctx: ToolContext) -> None:
    empty = await call(ctx, "run", command="")
    negative = await call(ctx, "run", command="true", timeout_s=-1)
    missing = await call(ctx, "run")

    assert "The argument 'command' is not valid" in empty.output
    assert "The argument 'timeout_s' is not valid" in negative.output
    assert missing.output == "The argument 'command' is required."
    assert not any(result.ok for result in (empty, negative, missing))

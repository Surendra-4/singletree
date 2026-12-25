"""What all tools share: argument errors, failures as results, and the output budget."""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

import pytest
from tool_support import call, refs

from singletree.events import Budgets
from singletree.protocols import (
    DirEntry,
    ExecResult,
    SandboxError,
    SandboxUnavailable,
    ToolContext,
)


async def test_an_unknown_argument_is_named_with_the_real_ones(ctx: ToolContext) -> None:
    result = await call(ctx, "read_file", file_path="a.txt")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "invalid_arguments"
    assert result.output == result.error.message
    assert result.output == (
        "The argument 'path' is required. There is no argument 'file_path'. "
        "The arguments are: path, start_line, max_lines."
    )


async def test_a_wrong_type_or_value_is_explained(ctx: ToolContext) -> None:
    wrong_type = await call(ctx, "list_files", depth="deep")
    too_small = await call(ctx, "list_files", depth=0)
    not_text = await call(ctx, "write_file", path="a.txt", content=["a", "b"])

    assert wrong_type.output.startswith(
        "The argument 'depth' is not valid: Input should be a valid"
    )
    assert too_small.output == (
        "The argument 'depth' is not valid: Input should be greater than or equal to 1."
    )
    assert not_text.output == "The argument 'content' is not valid: Input should be a valid string."
    assert not any(result.ok for result in (wrong_type, too_small, not_text))


async def test_numbers_and_booleans_written_as_strings_are_accepted(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "a.txt").write_text("x x\n")

    listed = await call(ctx, "list_files", depth="1")
    edited = await call(
        ctx, "edit_file", path="a.txt", old_text="x", new_text="y", replace_all="true"
    )

    assert listed.ok
    assert edited.ok
    assert (workspace / "a.txt").read_text() == "y y\n"


async def test_a_long_output_keeps_head_and_tail_and_is_saved_whole(
    ctx: ToolContext, workspace: Path
) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=1000))

    result = await call(ctx, "run", command="seq 1 2000")

    saved = ".singletree/outputs/call_1.txt"
    assert result.ok
    assert result.truncated
    assert result.full_output_path == saved
    assert len(result.output) <= 1000
    assert result.output.startswith("exit code 0\n1\n2\n3\n")
    assert result.output.endswith("\n1999\n2000")
    assert f"characters left out; the full output is in {saved} ...]" in result.output
    assert (workspace / saved).read_text() == "exit code 0\n" + "".join(
        f"{n}\n" for n in range(1, 2001)
    ).rstrip("\n")
    assert refs(result) == [("file", saved)]
    assert (await call(ctx, "read_file", path=saved, start_line=2000)).output.startswith(
        "2000\t1999"
    )


async def test_an_output_within_the_budget_is_left_alone(ctx: ToolContext, workspace: Path) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=1000))

    result = await call(ctx, "run", command="seq 1 200")

    assert not result.truncated
    assert result.full_output_path is None
    assert not (workspace / ".singletree").exists()


async def test_a_failed_command_with_long_output_is_cut_the_same_way(ctx: ToolContext) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=500))

    result = await call(ctx, "run", command="seq 1 2000; exit 2")

    assert not result.ok
    assert result.truncated
    assert result.error is not None
    assert result.error.message == "The command exited with code 2."
    assert result.output.startswith("The command exited with code 2.\n1\n2\n")


@pytest.mark.parametrize("call_id", ["../../../escape", "a/b", "call 1;rm -rf", ""])
async def test_the_saved_file_stays_in_the_outputs_directory_whatever_the_call_id(
    ctx: ToolContext, workspace: Path, call_id: str
) -> None:
    ctx = dataclasses.replace(ctx, call_id=call_id, budgets=Budgets(max_tool_output_chars=300))

    result = await call(ctx, "run", command="seq 1 500")

    assert result.full_output_path is not None
    saved = (workspace / result.full_output_path).resolve()
    assert saved.parent == workspace / ".singletree" / "outputs"
    assert saved.is_file()
    assert os.listdir(workspace) == [".singletree"]


class BrokenSandbox:
    """A sandbox whose disk is full and whose listing fails for a reason no model can fix."""

    async def exec(self, command: str, **_: object) -> ExecResult:
        return ExecResult(exit_code=0, stdout="line\n" * 1000, stderr="")

    async def write_file(self, path: str, data: bytes) -> None:
        raise SandboxError(f"Cannot write {path}: No space left on device.")

    async def stat(self, path: str) -> DirEntry | None:
        return None

    async def walk(self, path: str = ".", *, max_entries: int = 0) -> list[DirEntry]:
        raise SandboxUnavailable("the docker daemon is gone")


@pytest.fixture
def broken_ctx() -> ToolContext:
    budgets = Budgets(max_tool_output_chars=400)
    return ToolContext("ses_1", "tenant_1", "call_1", BrokenSandbox(), budgets)


async def test_when_the_whole_output_cannot_be_saved_the_result_says_so(
    broken_ctx: ToolContext,
) -> None:
    result = await call(broken_ctx, "run", command="make")

    assert result.ok
    assert result.truncated
    assert result.full_output_path is None
    assert result.refs == ()
    assert "the full output could not be saved (Cannot write" in result.output


async def test_a_refusal_by_the_sandbox_is_a_result(broken_ctx: ToolContext) -> None:
    result = await call(broken_ctx, "write_file", path="a.txt", content="x")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "refused"
    assert result.output == "Cannot write a.txt: No space left on device."


async def test_a_sandbox_fault_is_raised_not_reported_to_the_model(
    broken_ctx: ToolContext,
) -> None:
    with pytest.raises(SandboxUnavailable):
        await call(broken_ctx, "list_files")

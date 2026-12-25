"""list_files: the tree a model starts from, and the references it may use afterwards."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from tool_support import call, refs

from singletree.events import Budgets
from singletree.protocols import ToolContext


@pytest.fixture
def project(workspace: Path) -> Path:
    for path in ("README.md", "src/app.py", "src/util/text.py", "src/util/deep/x.py", ".git/HEAD"):
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text("x")
    (workspace / "empty").mkdir()
    return workspace


async def test_defaults_list_two_levels_from_the_root(ctx: ToolContext, project: Path) -> None:
    result = await call(ctx, "list_files")

    assert result.ok
    assert result.output.splitlines() == [
        ".git/",
        "README.md",
        "empty/",
        "src/",
        "src/app.py",
        "src/util/",
        "[3 more entries are below depth 2. List a directory to see inside it.]",
    ]
    assert refs(result) == [
        ("dir", ".git"),
        ("file", "README.md"),
        ("dir", "empty"),
        ("dir", "src"),
        ("file", "src/app.py"),
        ("dir", "src/util"),
    ]


async def test_depth_limits_how_far_down_the_listing_goes(ctx: ToolContext, project: Path) -> None:
    shallow = await call(ctx, "list_files", depth=1)
    deep = await call(ctx, "list_files", depth=4)

    assert shallow.output.splitlines()[:-1] == [".git/", "README.md", "empty/", "src/"]
    assert deep.output.splitlines() == [
        ".git/",
        "README.md",
        "empty/",
        "src/",
        "src/app.py",
        "src/util/",
        "src/util/deep/",
        "src/util/deep/x.py",
        "src/util/text.py",
    ]


@pytest.mark.parametrize("path", ["src", "./src/", "/workspace/src", "src/util/.."])
async def test_a_subdirectory_is_listed_with_paths_from_the_root(
    ctx: ToolContext, project: Path, path: str
) -> None:
    result = await call(ctx, "list_files", path=path, depth=1)

    assert result.output.splitlines() == ["src/app.py", "src/util/", mark(3, 1)]
    assert refs(result) == [("file", "src/app.py"), ("dir", "src/util")]


def mark(hidden: int, depth: int) -> str:
    return f"[{hidden} more entries are below depth {depth}. List a directory to see inside it.]"


async def test_an_empty_directory_says_so(ctx: ToolContext, project: Path) -> None:
    result = await call(ctx, "list_files", path="empty")

    assert result.ok
    assert result.output == "empty is an empty directory."
    assert result.refs == ()


async def test_the_harness_directory_is_not_listed(ctx: ToolContext, workspace: Path) -> None:
    (workspace / ".singletree" / "outputs").mkdir(parents=True)
    (workspace / ".singletree" / "outputs" / "call_0.txt").write_text("x")
    (workspace / ".singletree-like.txt").write_text("x")

    result = await call(ctx, "list_files")

    assert result.output == ".singletree-like.txt"


async def test_a_huge_tree_is_cut_with_a_note(ctx: ToolContext, workspace: Path) -> None:
    for index in range(2100):
        (workspace / f"f{index:04}.txt").write_text("")

    result = await call(ctx, "list_files")

    lines = result.output.splitlines()
    assert not result.truncated
    assert len(result.output) <= ctx.budgets.max_tool_output_chars
    assert lines[0] == "f0000.txt"
    assert (
        lines[-1] == f"[Stopped after {len(lines) - 1} entries. List a subdirectory to see more.]"
    )
    assert 1000 < len(lines) - 1 == len(result.refs) < 2000


async def test_a_tree_over_the_walk_limit_says_the_listing_stopped(
    ctx: ToolContext, workspace: Path
) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=100_000))
    for index in range(2100):
        (workspace / f"f{index:04}.txt").write_text("")

    result = await call(ctx, "list_files")

    assert result.output.splitlines()[-1] == (
        "[Stopped after 2000 entries. List a subdirectory to see more.]"
    )
    assert len(result.refs) == 2000


async def test_a_listing_cut_by_the_budget_keeps_the_shallow_entries(
    ctx: ToolContext, workspace: Path
) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=260))
    for directory in ("a", "b", "c"):
        (workspace / directory).mkdir()
        for index in range(20):
            (workspace / directory / f"{index:02}.txt").write_text("")

    result = await call(ctx, "list_files")

    assert result.output.splitlines() == [
        "a/",
        "a/00.txt",
        "a/01.txt",
        "a/02.txt",
        "a/03.txt",
        "a/04.txt",
        "b/",
        "c/",
        "[Stopped after 8 entries. List a subdirectory to see more.]",
    ]


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("missing", "missing does not exist."),
        ("README.md", "README.md is a file, not a directory."),
        ("../other", "../other leaves the workspace. Use a path inside the workspace."),
        (
            "/etc",
            "/etc is outside the workspace. "
            "Use a path relative to the workspace root, such as src/app.py.",
        ),
        ("a\0b", "The path contains a NUL byte. Use a plain path such as src/app.py."),
    ],
)
async def test_a_path_that_cannot_be_listed_is_explained(
    ctx: ToolContext, project: Path, path: str, message: str
) -> None:
    result = await call(ctx, "list_files", path=path)

    assert not result.ok
    assert result.output == message
    assert result.refs == ()


async def test_a_link_out_of_the_workspace_is_shown_but_not_entered(
    ctx: ToolContext, workspace: Path, tmp_path: Path
) -> None:
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("x")
    (workspace / "way_out").symlink_to(tmp_path / "outside")

    listed = await call(ctx, "list_files", depth=5)
    entered = await call(ctx, "list_files", path="way_out")

    assert listed.output == "way_out"
    assert not entered.ok
    assert "symbolic link that leaves the workspace" in entered.output

"""list_files: the tree a model starts from, and the references it may use afterwards."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from tool_support import call, refs

from singletree.events import Budgets, Features
from singletree.protocols import ToolContext


@pytest.fixture
def project(workspace: Path) -> Path:
    for path in ("README.md", "src/app.py", "src/util/text.py", "src/util/deep/x.py", ".git/HEAD"):
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text("x")
    (workspace / "empty").mkdir()
    return workspace


@pytest.fixture
def cut(ctx: ToolContext) -> ToolContext:
    """With features.full_listing off: every listing stops at its depth, as it always did."""
    return dataclasses.replace(ctx, features=Features(full_listing=False))


def files(workspace: Path, *paths: str) -> None:
    for path in paths:
        (workspace / path).parent.mkdir(parents=True, exist_ok=True)
        (workspace / path).write_text("")


async def test_defaults_list_two_levels_from_the_root(cut: ToolContext, project: Path) -> None:
    result = await call(cut, "list_files")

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


async def test_depth_limits_how_far_down_the_listing_goes(cut: ToolContext, project: Path) -> None:
    shallow = await call(cut, "list_files", depth=1)
    deep = await call(cut, "list_files", depth=4)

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
    cut: ToolContext, project: Path, path: str
) -> None:
    result = await call(cut, "list_files", path=path, depth=1)

    assert result.output.splitlines() == ["src/app.py", "src/util/", mark(3, 1)]
    assert refs(result) == [("file", "src/app.py"), ("dir", "src/util")]


def mark(hidden: int, depth: int) -> str:
    return f"[{hidden} more entries are below depth {depth}. List a directory to see inside it.]"


WHOLE = [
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


@pytest.mark.parametrize("depth", [1, 2])
async def test_a_small_tree_is_listed_whole_whatever_the_depth(
    ctx: ToolContext, project: Path, depth: int
) -> None:
    result = await call(ctx, "list_files", depth=depth)
    inside = await call(ctx, "list_files", path="src", depth=depth)

    assert result.output.splitlines() == WHOLE
    assert [value for _, value in refs(result)] == [line.rstrip("/") for line in WHOLE]
    assert inside.output.splitlines() == WHOLE[4:]


async def test_a_larger_tree_is_cut_at_the_depth_and_says_which_directories_hold_the_rest(
    ctx: ToolContext, workspace: Path
) -> None:
    for name in ("cron", "db", "nginx", "ssh"):
        files(workspace, *(f"etc/{name}/{index:02}.conf" for index in range(25)))

    result = await call(ctx, "list_files")

    assert result.output.splitlines() == [
        "etc/",
        "etc/cron/",
        "etc/db/",
        "etc/nginx/",
        "etc/ssh/",
        "[Not shown: 100 entries inside etc/cron/, etc/db/, etc/nginx/ and etc/ssh/. "
        "Call list_files with one of these as path.]",
    ]
    inside = await call(ctx, "list_files", path="etc/cron/")
    assert len(inside.output.splitlines()) == 25


async def test_at_most_five_directories_are_named(ctx: ToolContext, workspace: Path) -> None:
    for name in "abcdefg":
        files(workspace, *(f"{name}/{index:02}.txt" for index in range(15)))

    result = await call(ctx, "list_files", depth=1)

    assert result.output.splitlines()[-1] == (
        "[Not shown: 105 entries inside a/, b/, c/, d/, e/ and 2 more directories. "
        "Call list_files with one of these as path.]"
    )


async def test_long_directory_names_are_named_as_far_as_the_line_has_room(
    ctx: ToolContext, workspace: Path
) -> None:
    names = [f"{index}-{'x' * 60}" for index in range(6)]
    for name in names:
        files(workspace, *(f"{name}/{index:02}.txt" for index in range(20)))

    last = (await call(ctx, "list_files", depth=1)).output.splitlines()[-1]

    assert last == (
        f"[Not shown: 120 entries inside {names[0]}/ and 5 more directories. "
        "Call list_files with one of these as path.]"
    )
    assert len(last) <= 200


async def test_a_small_tree_over_the_output_budget_is_cut_at_the_depth(
    ctx: ToolContext, project: Path
) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=300))

    result = await call(ctx, "list_files")

    assert result.output.splitlines() == [
        *WHOLE[:6],
        "[Not shown: 3 entries inside src/util/. Call list_files with src/util/ as path.]",
    ]


async def test_one_entry_left_out_is_one_entry(ctx: ToolContext, workspace: Path) -> None:
    files(workspace, *(f"f{index:03}.txt" for index in range(100)), "x/y/z.txt")

    result = await call(ctx, "list_files")

    assert "x/y/" in result.output.splitlines()
    assert result.output.splitlines()[-1] == (
        "[Not shown: 1 entry inside x/y/. Call list_files with x/y/ as path.]"
    )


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

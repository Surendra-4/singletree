"""search: the same behaviour from ripgrep (in the sandbox image) and from the grep fallback."""

from __future__ import annotations

import dataclasses
import secrets
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from tool_support import call, refs

from singletree.config import SandboxConfig
from singletree.events import Budgets
from singletree.protocols import SandboxProvider, ToolContext
from singletree.sandbox import open_sandbox_provider

IMAGE = "singletree-sandbox:latest"
FILES = {
    "src/app.py": "import os\n\ndef main():\n    print('needle one')\n",
    "src/util.py": "NEEDLE = 2\n# needle two\n",
    "docs/guide.md": "No match here.\nA needle in the docs.\n",
    "a:b.txt": "needle in an odd name\n",
    ".hidden/notes.txt": "needle hidden\n",
    ".git/config": "needle in git\n",
    "node_modules/pkg/index.js": "needle in a dependency\n",
    ".singletree/outputs/call_0.txt": "needle in a saved output\n",
}


def grep_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SandboxProvider:
    """A process sandbox whose PATH has grep and no ripgrep, whatever the host has installed."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("grep", "mkdir", "mkfifo", "ln", "chmod"):
        found = shutil.which(name)
        assert found is not None
        (tools / name).symlink_to(found)
    monkeypatch.setenv("PATH", str(tools))
    return open_sandbox_provider(SandboxConfig(driver="unsafe-process", root=tmp_path / "root"))


def ripgrep_in_docker(tmp_path: Path) -> SandboxProvider:
    if shutil.which("docker") is None:
        pytest.skip("the docker command is not installed")
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode != 0:
        pytest.skip(f"{IMAGE} is not built: see deploy/sandbox.Dockerfile")
    return open_sandbox_provider(SandboxConfig(root=tmp_path / "root", memory_mb=256, pids=64))


@pytest.fixture(params=["grep", pytest.param("ripgrep", marks=pytest.mark.docker)])
async def ctx(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ToolContext]:
    """A workspace holding FILES, searched by one engine or the other."""
    engine: str = request.param
    provider = grep_only(tmp_path, monkeypatch) if engine == "grep" else ripgrep_in_docker(tmp_path)
    session_id = f"t{secrets.token_hex(6)}"
    try:
        sandbox = await provider.get(session_id, "tenant_1")
        for path, text in FILES.items():
            await sandbox.write_file(path, text.encode())
        has_ripgrep = await sandbox.exec("command -v rg", timeout_s=30)
        assert (has_ripgrep.exit_code == 0) == (engine == "ripgrep")
        yield ToolContext(session_id, "tenant_1", "call_1", sandbox, Budgets())
    finally:
        await provider.destroy(session_id)
        await provider.close()


async def test_matches_come_as_path_line_text_sorted_and_skip_vendored_trees(
    ctx: ToolContext,
) -> None:
    result = await call(ctx, "search", pattern="needle")

    assert result.ok
    assert result.output.splitlines() == [
        ".hidden/notes.txt:1: needle hidden",
        "a:b.txt:1: needle in an odd name",
        "docs/guide.md:2: A needle in the docs.",
        "src/app.py:4:     print('needle one')",
        "src/util.py:2: # needle two",
        "[5 matches]",
    ]
    assert refs(result) == [
        ("file", ".hidden/notes.txt"),
        ("file", "a:b.txt"),
        ("file", "docs/guide.md"),
        ("file", "src/app.py"),
        ("file", "src/util.py"),
    ]


async def test_the_pattern_is_a_regular_expression(ctx: ToolContext) -> None:
    result = await call(ctx, "search", pattern="^(NEEDLE|import) ")

    assert result.output.splitlines() == [
        "src/app.py:1: import os",
        "src/util.py:1: NEEDLE = 2",
        "[2 matches]",
    ]


async def test_path_narrows_the_search_to_a_directory_or_a_file(ctx: ToolContext) -> None:
    directory = await call(ctx, "search", pattern="needle", path="./src/")
    file = await call(ctx, "search", pattern="needle", path="docs/guide.md")

    assert directory.output.splitlines() == [
        "src/app.py:4:     print('needle one')",
        "src/util.py:2: # needle two",
        "[2 matches]",
    ]
    assert file.output.splitlines() == ["docs/guide.md:2: A needle in the docs.", "[1 matches]"]
    assert refs(file) == [("file", "docs/guide.md")]


async def test_glob_keeps_only_files_whose_name_matches(ctx: ToolContext) -> None:
    result = await call(ctx, "search", pattern="needle", glob="*.py")

    assert refs(result) == [("file", "src/app.py"), ("file", "src/util.py")]


async def test_max_results_cuts_the_list_and_says_there_is_more(ctx: ToolContext) -> None:
    result = await call(ctx, "search", pattern="needle", max_results=2)

    assert result.output.splitlines() == [
        ".hidden/notes.txt:1: needle hidden",
        "a:b.txt:1: needle in an odd name",
        "[The first 2 of 5 matches; there are more. "
        "Narrow the pattern, the path or the glob to see the rest.]",
    ]
    assert refs(result) == [("file", ".hidden/notes.txt"), ("file", "a:b.txt")]


async def test_a_file_that_could_not_be_searched_is_named_next_to_the_matches(
    ctx: ToolContext,
) -> None:
    await ctx.sandbox.exec(
        "mkdir part && echo needle > part/open.txt && echo needle > part/locked.txt"
        " && chmod 000 part/locked.txt",
        timeout_s=30,
    )

    result = await call(ctx, "search", pattern="needle", path="part")

    lines = result.output.splitlines()
    assert result.ok
    assert lines[:2] == ["part/open.txt:1: needle", "[1 matches]"]
    assert lines[2].startswith("[The search did not cover every file: ")
    assert "part/locked.txt" in lines[2]
    assert "Permission denied" in lines[2]


async def test_no_match_is_an_answer_not_a_failure(ctx: ToolContext) -> None:
    result = await call(ctx, "search", pattern="haystack")

    assert result.ok
    assert result.output == "No matches."
    assert result.refs == ()


async def test_a_pattern_that_is_not_a_regular_expression_is_explained(ctx: ToolContext) -> None:
    result = await call(ctx, "search", pattern="needle(")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "search_failed"
    assert result.output.startswith("The search failed: ")
    assert result.output.endswith("Check that the pattern is a valid regular expression.")


async def test_a_pattern_cannot_become_options_or_shell(ctx: ToolContext) -> None:
    dashed = await call(ctx, "search", pattern="--files")
    quoted = await call(ctx, "search", pattern="'; touch pwned; echo '")
    await ctx.sandbox.write_file("-rf", b"needle in a file named like an option\n")
    odd_path = await call(ctx, "search", pattern="needle", path="-rf")

    assert dashed.output == "No matches."
    assert quoted.output == "No matches."
    assert await ctx.sandbox.stat("pwned") is None
    assert odd_path.output.splitlines()[0] == "-rf:1: needle in a file named like an option"


async def test_long_matching_lines_are_cut(ctx: ToolContext) -> None:
    await ctx.sandbox.write_file("min.js", b"needle" + b"x" * 5000 + b"\n")

    result = await call(ctx, "search", pattern="needle", path="min.js")

    assert result.output.splitlines()[0] == "min.js:1: needle" + "x" * 234


async def test_more_matches_than_the_output_cap_are_reported_as_more(ctx: ToolContext) -> None:
    await ctx.sandbox.write_file("big.txt", b"".join(b"needle %05d\n" % n for n in range(20_000)))

    result = await call(ctx, "search", pattern="needle", path="big.txt", max_results=5000)

    lines = result.output.splitlines()
    assert lines[0] == "big.txt:1: needle 00000"
    assert lines[-1].startswith("[The first ")
    assert "there are more" in lines[-1]


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("nowhere", "nowhere does not exist. Use list_files to see what exists."),
        ("../x", "../x leaves the workspace. Use a path inside the workspace."),
        (
            "/etc",
            "/etc is outside the workspace. "
            "Use a path relative to the workspace root, such as src/app.py.",
        ),
        (
            "way_out",
            "way_out goes through a symbolic link that leaves the workspace. "
            "Use a path that stays inside the workspace.",
        ),
    ],
)
async def test_a_path_that_cannot_be_searched_is_explained(
    ctx: ToolContext, path: str, message: str
) -> None:
    await ctx.sandbox.exec("ln -s /etc way_out", timeout_s=30)

    result = await call(ctx, "search", pattern="root", path=path)

    assert not result.ok
    assert result.output == message


async def test_links_met_while_searching_are_not_followed(ctx: ToolContext) -> None:
    await ctx.sandbox.exec(
        "mkdir only && ln -s /etc only/way_out && ln -s /etc/passwd only/p", timeout_s=30
    )

    result = await call(ctx, "search", pattern="root", path="only")

    assert result.output == "No matches."


async def test_empty_and_invalid_arguments_are_refused(ctx: ToolContext) -> None:
    empty = await call(ctx, "search", pattern="")
    zero = await call(ctx, "search", pattern="x", max_results=0)

    assert "The argument 'pattern' is not valid" in empty.output
    assert "The argument 'max_results' is not valid" in zero.output


async def test_a_search_that_takes_too_long_is_stopped(ctx: ToolContext) -> None:
    await ctx.sandbox.exec("mkfifo slow", timeout_s=30)
    ctx = dataclasses.replace(ctx, budgets=Budgets(tool_timeout_s=0.5))

    result = await call(ctx, "search", pattern="needle", path="slow")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "timeout"
    assert result.output == "The search took longer than 0.5 s. Search a smaller path or use glob."

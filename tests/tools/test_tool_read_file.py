"""read_file: numbered lines, paging, and refusals a small model can act on."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from tool_support import call

from singletree.events import Budgets
from singletree.protocols import ToolContext


async def test_a_short_file_comes_whole_with_numbered_lines(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "a.py").write_text("import os\n\nprint(os.getcwd())\n")

    result = await call(ctx, "read_file", path="a.py")

    assert result.ok
    assert (
        result.output == "1\timport os\n2\t\n3\tprint(os.getcwd())\n[lines 1-3 of 3; end of file]"
    )
    assert result.refs == ()


async def test_the_default_is_200_lines_and_the_footer_says_how_to_go_on(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "long.txt").write_text("".join(f"line {n}\n" for n in range(1, 501)))

    first = await call(ctx, "read_file", path="long.txt")
    second = await call(ctx, "read_file", path="long.txt", start_line=201)
    last = await call(ctx, "read_file", path="long.txt", start_line=499, max_lines=50)

    assert first.output.splitlines()[0] == "1\tline 1"
    assert first.output.splitlines()[-2:] == [
        "200\tline 200",
        "[lines 1-200 of 500; continue with start_line=201]",
    ]
    assert second.output.splitlines()[0] == "201\tline 201"
    assert second.output.splitlines()[-1] == "[lines 201-400 of 500; continue with start_line=401]"
    assert last.output == "499\tline 499\n500\tline 500\n[lines 499-500 of 500; end of file]"


async def test_start_line_and_max_lines_select_a_window(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "f.txt").write_text("a\nb\nc\nd\ne")

    result = await call(ctx, "read_file", path="f.txt", start_line=2, max_lines=2)

    assert result.output == "2\tb\n3\tc\n[lines 2-3 of 5; continue with start_line=4]"


async def test_a_window_larger_than_the_output_budget_stops_early_and_says_where(
    ctx: ToolContext, workspace: Path
) -> None:
    ctx = dataclasses.replace(ctx, budgets=Budgets(max_tool_output_chars=600))
    (workspace / "wide.txt").write_text("".join("x" * 99 + "\n" for _ in range(50)))

    result = await call(ctx, "read_file", path="wide.txt")

    assert not result.truncated
    assert len(result.output) <= 600
    assert result.output.splitlines()[-1] == "[lines 1-3 of 50; continue with start_line=4]"


async def test_a_very_long_line_is_cut(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "min.js").write_text("a" * 5000 + "\nshort\n")

    result = await call(ctx, "read_file", path="min.js")

    lines = result.output.splitlines()
    assert lines[0] == "1\t" + "a" * 2000 + " [line cut, 3000 more characters]"
    assert lines[1] == "2\tshort"


async def test_windows_line_endings_are_not_shown(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "crlf.txt").write_bytes(b"one\r\ntwo\r\n")

    result = await call(ctx, "read_file", path="crlf.txt")

    assert result.output == "1\tone\n2\ttwo\n[lines 1-2 of 2; end of file]"


async def test_an_empty_file_says_so(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "empty.txt").write_text("")

    result = await call(ctx, "read_file", path="empty.txt")

    assert result.ok
    assert result.output == "empty.txt is empty."


async def test_a_file_over_the_read_limit_is_shown_as_far_as_it_goes(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "huge.log").write_text("0123456789" * 9 + "\n" * 1 + ("y" * 99 + "\n") * 12_000)

    tail = await call(ctx, "read_file", path="huge.log", start_line=9_995, max_lines=50)
    beyond = await call(ctx, "read_file", path="huge.log", start_line=11_000)

    assert tail.output.splitlines()[-1].startswith(
        "[lines 9995-10001; read_file stops after 1000000 bytes."
    )
    assert not beyond.ok
    assert beyond.output == (
        "start_line=11000 is past the first 1000000 bytes of huge.log, which is all read_file "
        "shows. Use search or run to see that part."
    )


@pytest.mark.parametrize(
    ("path", "kind", "message"),
    [
        (
            "nope.py",
            "not_found",
            "nope.py does not exist. Use list_files to see which files exist.",
        ),
        ("src", "refused", "src is a directory, not a file."),
        ("image.png", "not_text", "image.png is a binary file. read_file only shows text."),
        ("../x", "path_refused", "../x leaves the workspace. Use a path inside the workspace."),
        (
            "passwd",
            "refused",
            "passwd goes through a symbolic link that leaves the workspace. "
            "Use a path that stays inside the workspace.",
        ),
    ],
)
async def test_a_file_that_cannot_be_read_is_explained(
    ctx: ToolContext, workspace: Path, path: str, kind: str, message: str
) -> None:
    (workspace / "src").mkdir()
    (workspace / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR")
    (workspace / "passwd").symlink_to("/etc/passwd")

    result = await call(ctx, "read_file", path=path)

    assert not result.ok
    assert result.error is not None
    assert (result.error.kind, result.output) == (kind, message)


async def test_start_line_past_the_end_says_how_long_the_file_is(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "f.txt").write_text("a\nb\n")

    result = await call(ctx, "read_file", path="f.txt", start_line=3)

    assert not result.ok
    assert result.output == "f.txt has 2 lines, so start_line=3 is past its end."


async def test_text_that_is_not_utf8_is_still_shown(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "latin1.txt").write_bytes(b"caf\xe9\n")

    result = await call(ctx, "read_file", path="latin1.txt")

    assert result.output.splitlines()[0] == "1\tcaf\ufffd"

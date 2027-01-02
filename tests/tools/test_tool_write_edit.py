"""write_file and edit_file: the two tools that change files."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from tool_support import call, refs

from singletree.events import Features
from singletree.protocols import ToolContext


async def test_write_creates_the_file_and_its_parents(ctx: ToolContext, workspace: Path) -> None:
    result = await call(ctx, "write_file", path="./pkg/sub/mod.py", content="a = 1\nb = 2\n")

    assert result.ok
    assert result.output == "Wrote pkg/sub/mod.py (2 lines)."
    assert refs(result) == [("file", "pkg/sub/mod.py")]
    assert (workspace / "pkg/sub/mod.py").read_text() == "a = 1\nb = 2\n"


async def test_write_replaces_what_was_there(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "a.txt").write_text("old and longer")

    result = await call(ctx, "write_file", path="a.txt", content="new")

    assert result.output == "Wrote a.txt (1 line)."
    assert (workspace / "a.txt").read_text() == "new"


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("../escape.txt", "path_refused"),
        ("/etc/cron.d/x", "path_refused"),
        ("a\0b", "path_refused"),
        ("way_out/new.txt", "refused"),
        ("passwd", "refused"),
        ("dir", "refused"),
        (".singletree/outputs/call_1.txt", "denied"),
        ("./x/../.singletree/state", "denied"),
        ("/workspace/.singletree", "denied"),
    ],
)
@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
async def test_changing_a_path_that_is_off_limits_is_refused(
    ctx: ToolContext, workspace: Path, tmp_path: Path, tool: str, path: str, kind: str
) -> None:
    (tmp_path / "outside").mkdir()
    (workspace / "way_out").symlink_to(tmp_path / "outside")
    (workspace / "passwd").symlink_to("/etc/passwd")
    (workspace / "dir").mkdir()
    args = {"content": "x"} if tool == "write_file" else {"old_text": "root", "new_text": "x"}

    result = await call(ctx, tool, path=path, **args)

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == kind
    assert list((tmp_path / "outside").iterdir()) == []
    assert not (workspace / ".singletree").exists()
    assert not (tmp_path / "workspaces" / "escape.txt").exists()


async def test_edit_replaces_the_one_match(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "a.py").write_text("def f():\n    return 1\n\ndef g():\n    return 2\n")

    result = await call(
        ctx, "edit_file", path="a.py", old_text="    return 2\n", new_text="    return 3\n"
    )

    assert result.ok
    assert result.output == "Edited a.py: replaced 1 match, first at line 5."
    assert result.refs == ()
    assert (workspace / "a.py").read_text() == "def f():\n    return 1\n\ndef g():\n    return 3\n"


async def test_edit_refuses_several_matches_and_says_where_they_are(
    ctx: ToolContext, workspace: Path
) -> None:
    original = "x = 1\ny = 2\nx = 1\nz = 3\nx = 1\n"
    (workspace / "a.py").write_text(original)

    result = await call(ctx, "edit_file", path="a.py", old_text="x = 1", new_text="x = 9")

    assert not result.ok
    assert result.error is not None
    assert result.error.kind == "ambiguous_match"
    assert result.output == (
        "old_text matches 3 times in a.py:\n"
        "  line 1, at the start of the file\n"
        "  line 3, after the line `y = 2`\n"
        "  line 5, after the line `z = 3`\n"
        "To change one of them, put the line above it at the start of both old_text and "
        "new_text. Set replace_all to true only if all 3 should change."
    )
    assert (workspace / "a.py").read_text() == original


async def test_with_match_context_off_several_matches_are_told_by_line_number(
    ctx: ToolContext, workspace: Path
) -> None:
    ctx = dataclasses.replace(ctx, features=Features(match_context=False))
    (workspace / "a.py").write_text("x = 1\ny = 2\nx = 1\nz = 3\nx = 1\n")

    result = await call(ctx, "edit_file", path="a.py", old_text="x = 1", new_text="x = 9")

    assert result.error is not None
    assert result.error.kind == "ambiguous_match"
    assert result.output == (
        "old_text matches 3 times in a.py (lines 1, 3, 5). Add neighbouring lines to old_text "
        "until it matches once, or set replace_all to true."
    )


async def test_the_line_above_a_match_is_the_nearest_that_is_not_blank_cut_to_80_characters(
    ctx: ToolContext, workspace: Path
) -> None:
    long = "# " + "y" * 100
    (workspace / "a.ini").write_text(f"[a]\nport = 1\n\t{long}\n   \n\nport = 1\n")

    result = await call(ctx, "edit_file", path="a.ini", old_text="port = 1", new_text="port = 2")

    assert result.output.splitlines()[1:3] == [
        "  line 2, after the line `[a]`",
        f"  line 6, after the line `\t{long[:76]}...`",
    ]


async def test_a_match_of_several_lines_is_placed_by_its_first_line(
    ctx: ToolContext, workspace: Path
) -> None:
    text = "[a]\nhost = x\nport = 1\n[b]\nhost = x\nport = 1\n"
    (workspace / "a.ini").write_bytes(text.replace("\n", "\r\n").encode())

    result = await call(
        ctx, "edit_file", path="a.ini", old_text="host = x\nport = 1", new_text="host = y"
    )

    assert result.output.splitlines()[:3] == [
        "old_text matches 2 times in a.ini:",
        "  line 2, after the line `[a]`",
        "  line 5, after the line `[b]`",
    ]


async def test_at_most_five_matches_are_placed(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "a.txt").write_text("".join(f"n{index}\nx\n" for index in range(7)))

    result = await call(ctx, "edit_file", path="a.txt", old_text="x", new_text="y")

    assert result.output.splitlines() == [
        "old_text matches 7 times in a.txt:",
        *(f"  line {2 * index + 2}, after the line `n{index}`" for index in range(5)),
        "  and 2 more",
        "To change one of them, put the line above it at the start of both old_text and "
        "new_text. Set replace_all to true only if all 7 should change.",
    ]


async def test_edit_with_replace_all_changes_every_match(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "a.py").write_text("x = 1\ny = 2\nx = 1\n")

    result = await call(
        ctx, "edit_file", path="a.py", old_text="x = 1", new_text="x = 9", replace_all=True
    )

    assert result.output == "Edited a.py: replaced 2 matches, first at line 1."
    assert (workspace / "a.py").read_text() == "x = 9\ny = 2\nx = 9\n"


async def test_edit_can_delete_text(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "a.txt").write_text("keep\ndrop\nkeep\n")

    result = await call(ctx, "edit_file", path="a.txt", old_text="drop\n", new_text="")

    assert result.ok
    assert (workspace / "a.txt").read_text() == "keep\nkeep\n"


@pytest.mark.parametrize(
    ("old_text", "message"),
    [
        (
            "return 3",
            "old_text was not found in a.py. "
            "Read the file again and copy the exact text, including indentation.",
        ),
        (
            "def f():\n  return 1",
            "old_text was not found in a.py, but line 1 differs from it only in spaces or "
            "indentation. Read those lines again and copy them exactly.",
        ),
        (
            "1\tdef g():\n2\t    return 1",
            "old_text contains the line numbers that read_file prints. "
            "Remove them and keep only the text after each tab.",
        ),
    ],
)
async def test_edit_with_no_match_says_what_to_do_next(
    ctx: ToolContext, workspace: Path, old_text: str, message: str
) -> None:
    (workspace / "a.py").write_text("def f():\n    return 1\n")

    result = await call(ctx, "edit_file", path="a.py", old_text=old_text, new_text="pass")

    assert not result.ok
    assert result.error is not None
    assert (result.error.kind, result.output) == ("no_match", message)
    assert (workspace / "a.py").read_text() == "def f():\n    return 1\n"


@pytest.mark.parametrize(
    ("old_text", "new_text"),
    [
        ("2\t    return 1", "2\t    return 2"),
        ("2\t    return 1", "    return 2"),
        ("     2\t    return 1", "     2\t    return 2"),
    ],
)
async def test_edit_leaves_out_line_numbers_copied_from_read_file(
    ctx: ToolContext, workspace: Path, old_text: str, new_text: str
) -> None:
    (workspace / "a.py").write_text("def f():\n    return 1\n")

    result = await call(ctx, "edit_file", path="a.py", old_text=old_text, new_text=new_text)

    assert result.output == (
        "Edited a.py: replaced 1 match, first at line 2. "
        "The line numbers copied from read_file were left out."
    )
    assert (workspace / "a.py").read_text() == "def f():\n    return 2\n"


async def test_edit_with_line_numbers_over_several_lines(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "a.py").write_text("def f():\n\n    return 1\n")

    result = await call(
        ctx,
        "edit_file",
        path="a.py",
        old_text="1\tdef f():\n2\t\n3\t    return 1",
        new_text="1\tdef g():\n2\t\n3\t    return 1",
    )

    assert result.ok
    assert (workspace / "a.py").read_text() == "def g():\n\n    return 1\n"


async def test_edit_keeps_text_that_really_starts_with_a_number_and_a_tab(
    ctx: ToolContext, workspace: Path
) -> None:
    """A tab-separated file has such lines of its own: they match as they are."""
    (workspace / "rows.tsv").write_text("1\tanna\n2\tben\n")

    result = await call(ctx, "edit_file", path="rows.tsv", old_text="2\tben", new_text="2\tbea")

    assert result.output == "Edited rows.tsv: replaced 1 match, first at line 2."
    assert (workspace / "rows.tsv").read_text() == "1\tanna\n2\tbea\n"


async def test_edit_with_line_numbers_that_would_change_nothing_is_refused(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "a.py").write_text("def f():\n    return 1\n")

    result = await call(
        ctx, "edit_file", path="a.py", old_text="2\t    return 1", new_text="    return 1"
    )

    assert not result.ok
    assert result.output == "old_text and new_text are the same, so nothing would change."
    assert (workspace / "a.py").read_text() == "def f():\n    return 1\n"


async def test_edit_rejects_arguments_that_cannot_change_anything(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "a.txt").write_text("text")

    empty = await call(ctx, "edit_file", path="a.txt", old_text="", new_text="x")
    same = await call(ctx, "edit_file", path="a.txt", old_text="text", new_text="text")

    assert empty.output == (
        "old_text is empty. Give the exact text to replace, or use write_file for a new file."
    )
    assert same.output == "old_text and new_text are the same, so nothing would change."
    assert not any(result.ok for result in (empty, same))


async def test_edit_explains_files_it_cannot_work_on(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "data.bin").write_bytes(b"\xff\xfe\x00\x01")
    (workspace / "huge.txt").write_text("x" * 1_000_001)

    missing = await call(ctx, "edit_file", path="nope.py", old_text="a", new_text="b")
    binary = await call(ctx, "edit_file", path="data.bin", old_text="a", new_text="b")
    huge = await call(ctx, "edit_file", path="huge.txt", old_text="x", new_text="y")

    assert missing.output == "nope.py does not exist. Use list_files to see which files exist."
    assert binary.output == "data.bin is not UTF-8 text, so edit_file cannot change it."
    assert huge.output == (
        "huge.txt is larger than 1000000 bytes, which is too large for edit_file. "
        "Change it with run, for example with sed."
    )
    assert not any(result.ok for result in (missing, binary, huge))


async def test_edit_matches_plain_line_breaks_against_windows_ones(
    ctx: ToolContext, workspace: Path
) -> None:
    (workspace / "crlf.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")

    result = await call(ctx, "edit_file", path="crlf.txt", old_text="one\ntwo", new_text="1\n2")

    assert result.ok
    assert (workspace / "crlf.txt").read_bytes() == b"1\r\n2\r\nthree\r\n"


async def test_edit_keeps_the_file_mode(ctx: ToolContext, workspace: Path) -> None:
    (workspace / "run.sh").write_text("#!/bin/sh\necho one\n")
    (workspace / "run.sh").chmod(0o755)

    await call(ctx, "edit_file", path="run.sh", old_text="one", new_text="two")

    assert (workspace / "run.sh").read_text() == "#!/bin/sh\necho two\n"
    assert (workspace / "run.sh").stat().st_mode & 0o777 == 0o755

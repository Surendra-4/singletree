"""The file tools: list_files, read_file, write_file and edit_file."""

from __future__ import annotations

import re
from collections.abc import Sequence

from pydantic import Field

from singletree.events import Ref
from singletree.protocols import DirEntry, SandboxError, ToolContext, ToolOutput, ToolSpec
from singletree.tools.base import (
    Args,
    BuiltinTool,
    ToolFailure,
    in_harness_dir,
    workspace_path,
    writable_path,
)

_WALK_LIMIT = 2000  # entries one listing looks at
_WHOLE_LIMIT = 100  # with features.full_listing, a tree this small is listed whatever the depth
_DIRS_NAMED = 5  # directories a listing cut by depth names as holding what it left out
_READ_LIMIT = 1_000_000  # bytes of a file that read_file and edit_file work with
_LINE_LIMIT = 2000  # characters of one line that read_file shows
_FOOTER_ROOM = 200  # characters of the output budget kept for the note on the last line
_MATCHES_SHOWN = 5  # matches of an ambiguous old_text that are located
_QUOTE_CHARS = 80  # of a line quoted to say where a match is
_NUMBERED = re.compile(r"\s*\d+\t")


class ListFilesArgs(Args):
    path: str = "."
    depth: int = Field(default=2, ge=1)


class ReadFileArgs(Args):
    path: str
    start_line: int = Field(default=1, ge=1)
    max_lines: int = Field(default=200, ge=1)


class WriteFileArgs(Args):
    path: str
    content: str


class EditFileArgs(Args):
    path: str
    old_text: str
    new_text: str
    replace_all: bool = False


async def _list_files(args: ListFilesArgs, ctx: ToolContext) -> ToolOutput:
    path = workspace_path(args.path)
    walked = await ctx.sandbox.walk(path, max_entries=_WALK_LIMIT)
    entries = [entry for entry in walked if not in_harness_dir(entry.path)]
    if not entries:
        return ToolOutput(ok=True, output=f"{path} is an empty directory.")
    full = ctx.features.full_listing
    room = ctx.budgets.max_tool_output_chars - _FOOTER_ROOM
    # A small model reads a line about entries left out as a fault of the tool and asks again: in
    # a 2B measurement all 9 attempts that were shown one failed. So a small tree is shown whole.
    whole = (
        full
        and len(walked) < _WALK_LIMIT
        and len(entries) <= _WHOLE_LIMIT
        and sum(len(entry.path) + 2 for entry in entries) <= room
    )
    # The walk is breadth-first: its first entry is a direct child of `path`, and cutting it
    # short where the output budget ends drops the deepest entries, never a shallow one.
    deepest = entries[0].path.count("/") + args.depth - 1
    wanted = entries if whole else [entry for entry in entries if entry.path.count("/") <= deepest]
    shown: list[DirEntry] = []
    for entry in wanted:
        room -= len(entry.path) + 2
        if room < 0 and shown:
            break
        shown.append(entry)
    shown.sort(key=lambda entry: entry.path.split("/"))
    lines = [entry.path + "/" if entry.is_dir else entry.path for entry in shown]
    if len(shown) < len(wanted) or len(walked) == _WALK_LIMIT:
        lines.append(f"[Stopped after {len(shown)} entries. List a subdirectory to see more.]")
    elif len(shown) < len(entries) and full:
        lines.append(_left_out(entries, deepest))
    elif len(shown) < len(entries):
        lines.append(
            f"[{len(entries) - len(shown)} more entries are below depth {args.depth}. "
            "List a directory to see inside it.]"
        )
    refs = tuple(Ref(kind="dir" if entry.is_dir else "file", value=entry.path) for entry in shown)
    return ToolOutput(ok=True, output="\n".join(lines), refs=refs)


def _left_out(entries: Sequence[DirEntry], deepest: int) -> str:
    """The last line of a listing cut by depth: how many entries it leaves out and which of the
    directories it shows hold them, so that the next call can list one of those. As many of
    them are named as fit the room kept for the line."""
    hidden = [entry.path for entry in entries if entry.path.count("/") > deepest]
    inside = sorted(
        {"/".join(path.split("/")[: deepest + 1]) + "/" for path in hidden},
        key=lambda directory: directory.split("/"),
    )
    count = "1 entry" if len(hidden) == 1 else f"{len(hidden)} entries"
    call = (
        f"Call list_files with {inside[0]} as path."
        if len(inside) == 1
        else "Call list_files with one of these as path."
    )
    lines = [
        f"[Not shown: {count} inside {_named(inside, named)}. {call}]"
        for named in range(min(len(inside), _DIRS_NAMED), 0, -1)
    ]
    return next((line for line in lines if len(line) <= _FOOTER_ROOM), lines[-1])


def _named(directories: Sequence[str], named: int) -> str:
    """The first `named` of the directories, and how many more there are."""
    rest = len(directories) - named
    if rest:
        more = "1 more directory" if rest == 1 else f"{rest} more directories"
        return f"{', '.join(directories[:named])} and {more}"
    if named == 1:
        return directories[0]
    return f"{', '.join(directories[: named - 1])} and {directories[named - 1]}"


async def _read(ctx: ToolContext, path: str) -> bytes:
    """Up to one byte more than the read limit, so the caller can tell a longer file."""
    try:
        return await ctx.sandbox.read_file(path, max_bytes=_READ_LIMIT + 1)
    except SandboxError as refused:
        if await ctx.sandbox.stat(path) is None:
            raise ToolFailure(
                "not_found", f"{path} does not exist. Use list_files to see which files exist."
            ) from None
        raise ToolFailure("refused", str(refused)) from None


async def _read_file(args: ReadFileArgs, ctx: ToolContext) -> ToolOutput:
    path = workspace_path(args.path)
    data = await _read(ctx, path)
    cut = len(data) > _READ_LIMIT
    data = data[:_READ_LIMIT]
    if b"\0" in data:
        raise ToolFailure("not_text", f"{path} is a binary file. read_file only shows text.")
    lines = data.decode("utf-8", "replace").split("\n")
    if lines[-1] == "":
        lines.pop()  # the file ends with a line break, which does not start another line
    if not lines:
        return ToolOutput(ok=True, output=f"{path} is empty.")
    total = f"{len(lines)}+" if cut else str(len(lines))
    if args.start_line > len(lines):
        if cut:
            raise ToolFailure(
                "out_of_range",
                f"start_line={args.start_line} is past the first {_READ_LIMIT} bytes of {path}, "
                "which is all read_file shows. Use search or run to see that part.",
            )
        raise ToolFailure(
            "out_of_range",
            f"{path} has {total} lines, so start_line={args.start_line} is past its end.",
        )
    room = ctx.budgets.max_tool_output_chars - _FOOTER_ROOM
    shown: list[str] = []
    for number, line in enumerate(
        lines[args.start_line - 1 : args.start_line - 1 + args.max_lines], args.start_line
    ):
        text = line.removesuffix("\r")
        if len(text) > _LINE_LIMIT:
            text = f"{text[:_LINE_LIMIT]} [line cut, {len(text) - _LINE_LIMIT} more characters]"
        room -= len(text) + len(str(number)) + 2
        if room < 0 and shown:
            break
        shown.append(f"{number}\t{text}")
    last = args.start_line + len(shown) - 1
    if last < len(lines):
        footer = f"[lines {args.start_line}-{last} of {total}; continue with start_line={last + 1}]"
    elif cut:
        footer = (
            f"[lines {args.start_line}-{last}; read_file stops after {_READ_LIMIT} bytes. "
            "Use search or run to see the rest.]"
        )
    else:
        footer = f"[lines {args.start_line}-{last} of {total}; end of file]"
    return ToolOutput(ok=True, output="\n".join([*shown, footer]))


async def _write_file(args: WriteFileArgs, ctx: ToolContext) -> ToolOutput:
    path = writable_path(args.path)
    await ctx.sandbox.write_file(path, args.content.encode())
    lines = len(args.content.splitlines())
    size = "1 line" if lines == 1 else f"{lines} lines"
    return ToolOutput(
        ok=True, output=f"Wrote {path} ({size}).", refs=(Ref(kind="file", value=path),)
    )


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _matches(text: str, wanted: str) -> list[int]:
    """Line numbers where the non-overlapping occurrences of `wanted` start."""
    lines = []
    offset = text.find(wanted)
    while offset != -1:
        lines.append(_line_of(text, offset))
        offset = text.find(wanted, offset + len(wanted))
    return lines


def _without_line_numbers(text: str) -> str | None:
    """`text` without the line number read_file prints before every line, or None when some
    line of it has none."""
    lines = text.split("\n")
    if not text.strip() or not all(_NUMBERED.match(line) for line in lines if line.strip()):
        return None
    return "\n".join(_NUMBERED.sub("", line, count=1) for line in lines)


def _why_no_match(text: str, wanted: str, path: str) -> str:
    """The most useful thing to say when `wanted` is not in the file."""
    wanted_lines = [line.strip() for line in wanted.strip().split("\n")]
    if wanted.strip() and all(_NUMBERED.match(line) for line in wanted.split("\n") if line.strip()):
        return (
            "old_text contains the line numbers that read_file prints. "
            "Remove them and keep only the text after each tab."
        )
    file_lines = [line.strip() for line in text.split("\n")]
    for start in range(len(file_lines) - len(wanted_lines) + 1):
        if file_lines[start : start + len(wanted_lines)] == wanted_lines:
            return (
                f"old_text was not found in {path}, but line {start + 1} differs from it only "
                "in spaces or indentation. Read those lines again and copy them exactly."
            )
    return (
        f"old_text was not found in {path}. "
        "Read the file again and copy the exact text, including indentation."
    )


def _where_matches(text: str, found: Sequence[int], path: str) -> str:
    """Each match of an old_text found more than once, told apart by the nearest line above it
    that is not blank. The message that offered replace_all as the way out was given to 3
    attempts of a 2B model: all 3 set replace_all next and failed, as the task wanted one match
    changed."""
    lines = text.split("\n")
    where = [f"old_text matches {len(found)} times in {path}:"]
    for number in found[:_MATCHES_SHOWN]:
        above = next((lines[i] for i in range(number - 2, -1, -1) if lines[i].strip()), None)
        if above is None:
            where.append(f"  line {number}, at the start of the file")
            continue
        above = above.removesuffix("\r")
        if len(above) > _QUOTE_CHARS:
            above = above[: _QUOTE_CHARS - 3] + "..."
        where.append(f"  line {number}, after the line `{above}`")
    if len(found) > _MATCHES_SHOWN:
        where.append(f"  and {len(found) - _MATCHES_SHOWN} more")
    where.append(
        "To change one of them, put the line above it at the start of both old_text and "
        f"new_text. Set replace_all to true only if all {len(found)} should change."
    )
    return "\n".join(where)


async def _edit_file(args: EditFileArgs, ctx: ToolContext) -> ToolOutput:
    path = writable_path(args.path)
    if args.old_text == "":
        raise ToolFailure(
            "invalid_arguments",
            "old_text is empty. Give the exact text to replace, or use write_file for a new file.",
        )
    if args.old_text == args.new_text:
        raise ToolFailure(
            "invalid_arguments", "old_text and new_text are the same, so nothing would change."
        )
    data = await _read(ctx, path)
    if len(data) > _READ_LIMIT:
        raise ToolFailure(
            "too_large",
            f"{path} is larger than {_READ_LIMIT} bytes, which is too large for edit_file. "
            "Change it with run, for example with sed.",
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolFailure(
            "not_text", f"{path} is not UTF-8 text, so edit_file cannot change it."
        ) from None
    old, new = args.old_text, args.new_text
    if "\r\n" in text and "\r\n" not in old:
        # A model writes plain line breaks; match them against the file's Windows ones.
        old, new = old.replace("\n", "\r\n"), new.replace("\n", "\r\n")
    found = _matches(text, old)
    numbers_left_out = ""
    if not found:
        # A model copies the lines as read_file printed them, numbers and all. What it means
        # is plain, so the edit is made rather than refused: Qwen3.5-2B sent the same numbered
        # text five times in a row after being told to take the numbers off.
        bare = _without_line_numbers(old)
        if bare is not None and _matches(text, bare):
            bare_new = _without_line_numbers(new)
            old, new = bare, new if bare_new is None else bare_new
            if old == new:
                raise ToolFailure(
                    "invalid_arguments",
                    "old_text and new_text are the same, so nothing would change.",
                )
            found = _matches(text, old)
            numbers_left_out = " The line numbers copied from read_file were left out."
    if not found:
        raise ToolFailure("no_match", _why_no_match(text, args.old_text, path))
    if len(found) > 1 and not args.replace_all and ctx.features.match_context:
        raise ToolFailure("ambiguous_match", _where_matches(text, found, path))
    if len(found) > 1 and not args.replace_all:
        where = ", ".join(str(line) for line in found[:5]) + (", ..." if len(found) > 5 else "")
        raise ToolFailure(
            "ambiguous_match",
            f"old_text matches {len(found)} times in {path} (lines {where}). Add neighbouring "
            "lines to old_text until it matches once, or set replace_all to true.",
        )
    await ctx.sandbox.write_file(path, text.replace(old, new).encode())
    count = "1 match" if len(found) == 1 else f"{len(found)} matches"
    return ToolOutput(
        ok=True,
        output=f"Edited {path}: replaced {count}, first at line {found[0]}.{numbers_left_out}",
    )


LIST_FILES = BuiltinTool(
    ToolSpec(
        name="list_files",
        description=(
            "List the files and directories under a directory, one path per line from the "
            "workspace root. Directories end with /."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Directory to list.", "default": "."},
                "depth": {
                    "type": "integer",
                    "description": "How many levels to show.",
                    "minimum": 1,
                    "default": 2,
                },
            },
            "required": [],
            "additionalProperties": False,
        },
    ),
    ListFilesArgs,
    _list_files,
)

READ_FILE = BuiltinTool(
    ToolSpec(
        name="read_file",
        description=(
            "Read a text file. Each line comes as its number, a tab, then the text. "
            "The last line says whether more lines remain."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to read."},
                "start_line": {
                    "type": "integer",
                    "description": "First line to return.",
                    "minimum": 1,
                    "default": 1,
                },
                "max_lines": {
                    "type": "integer",
                    "description": "How many lines to return.",
                    "minimum": 1,
                    "default": 200,
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
        ref_params={"path": "file"},
    ),
    ReadFileArgs,
    _read_file,
)

WRITE_FILE = BuiltinTool(
    ToolSpec(
        name="write_file",
        description=(
            "Create a file or replace all of its content. Missing parent directories are created."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to create or overwrite."},
                "content": {"type": "string", "description": "The whole new content."},
            },
            "required": ["path", "content"],
            "additionalProperties": False,
        },
        mutating=True,
    ),
    WriteFileArgs,
    _write_file,
)

EDIT_FILE = BuiltinTool(
    ToolSpec(
        name="edit_file",
        description=(
            "Replace a piece of text in a file. old_text must match the file exactly and "
            "only once, unless replace_all is true."
        ),
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "File to change."},
                "old_text": {
                    "type": "string",
                    "description": "Exact text to replace, including indentation.",
                },
                "new_text": {"type": "string", "description": "Text to put in its place."},
                "replace_all": {
                    "type": "boolean",
                    "description": "Replace every match instead of requiring exactly one.",
                    "default": False,
                },
            },
            "required": ["path", "old_text", "new_text"],
            "additionalProperties": False,
        },
        mutating=True,
        # Not safe to repeat after a crash: when new_text contains old_text, a second run
        # would apply the change twice.
        idempotent=False,
        ref_params={"path": "file"},
    ),
    EditFileArgs,
    _edit_file,
)

"""Tool-name and argument repair: every rule before and after, and what is left alone."""

from __future__ import annotations

import copy

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from singletree.actions.repair import fit_arguments, resolve_tool, unknown_tool
from singletree.protocols import ToolSpec

SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "max_lines": {"type": "integer", "default": 200},
        "ratio": {"type": "number"},
        "replace_all": {"type": "boolean"},
        "globs": {"type": "array", "items": {"type": "string"}},
        "mode": {"type": "string", "enum": ["fast", "full"], "default": "fast"},
        "timeout_s": {"type": ["number", "null"]},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"line": {"type": "integer"}},
                "required": ["line"],
            },
        },
    },
    "required": ["path", "mode"],
    "additionalProperties": False,
}


@pytest.mark.parametrize(
    ("written", "resolved", "note"),
    [
        ("read_file", "read_file", None),
        ("Read_File", "read_file", 'tool name "Read_File" read as "read_file"'),
        ("read_fil", "read_file", 'tool name "read_fil" read as "read_file"'),
        ("readfiles", "read_file", 'tool name "readfiles" read as "read_file"'),
        ("ReadFile", "read_file", 'tool name "ReadFile" read as "read_file"'),
        ("open_document", None, None),
        ("", None, None),
    ],
)
def test_tool_names_resolve_exactly_then_by_case_then_by_distance(
    tools: tuple[ToolSpec, ...], written: str, resolved: str | None, note: str | None
) -> None:
    spec, notes = resolve_tool(written, tools, repair=True)

    assert (spec.name if spec else None) == resolved
    assert notes == ((note,) if note else ())


def test_a_name_close_to_two_tools_is_not_guessed(tools: tuple[ToolSpec, ...]) -> None:
    twins = [tools[0].model_copy(update={"name": name}) for name in ("get_a", "get_b")]

    assert resolve_tool("get_c", twins, repair=True) == (None, ())


def test_without_repair_only_the_exact_name_resolves(tools: tuple[ToolSpec, ...]) -> None:
    assert resolve_tool("Read_File", tools, repair=False) == (None, ())
    assert resolve_tool("read_file", tools, repair=False) == (tools[1], ())


def test_an_unknown_tool_error_lists_the_tools(tools: tuple[ToolSpec, ...]) -> None:
    error = unknown_tool("open_document", tools)

    assert error.kind == "unknown_tool"
    assert error.message == (
        'There is no tool "open_document". Available tools: list_files, read_file, search, '
        "write_file, edit_file, run."
    )


@pytest.mark.parametrize(
    ("before", "after", "note"),
    [
        ({"max_lines": "20"}, {"max_lines": 20}, 'max_lines: "20" read as 20'),
        ({"max_lines": " 3.0 "}, {"max_lines": 3}, 'max_lines: " 3.0 " read as 3'),
        ({"ratio": "0.25"}, {"ratio": 0.25}, 'ratio: "0.25" read as 0.25'),
        ({"ratio": "2"}, {"ratio": 2}, 'ratio: "2" read as 2'),
        ({"replace_all": "True"}, {"replace_all": True}, 'replace_all: "True" read as true'),
        ({"globs": "*.py"}, {"globs": ["*.py"]}, 'globs: "*.py" read as ["*.py"]'),
        ({"timeout_s": "1.5"}, {"timeout_s": 1.5}, 'timeout_s: "1.5" read as 1.5'),
        ({"ratio": None}, {}, "ratio: dropped null"),
        ({"edits": [{"line": "7"}]}, {"edits": [{"line": 7}]}, 'edits[0].line: "7" read as 7'),
        ({"verbose": True, "color": 1}, {}, 'dropped unknown arguments "verbose", "color"'),
    ],
)
def test_each_argument_fix(
    before: dict[str, JsonValue], after: dict[str, JsonValue], note: str
) -> None:
    given_args: dict[str, JsonValue] = {"path": "a.py", "mode": "full", **before}
    untouched = copy.deepcopy(given_args)

    args, notes, invalid = fit_arguments(given_args, SCHEMA, repair=True)

    assert args == {"path": "a.py", "mode": "full", **after}
    assert notes == (note,)
    assert invalid is None
    assert given_args == untouched


def test_a_missing_required_argument_with_a_default_is_filled() -> None:
    args, notes, invalid = fit_arguments({"path": "a.py"}, SCHEMA, repair=True)

    assert args == {"path": "a.py", "mode": "fast"}
    assert notes == ('filled the default of argument "mode"',)
    assert invalid is None


def test_fixes_chain_until_the_arguments_fit() -> None:
    args, notes, invalid = fit_arguments(
        {"path": "a.py", "mode": None, "max_lines": "5", "extra": 1}, SCHEMA, repair=True
    )

    assert args == {"path": "a.py", "mode": "fast", "max_lines": 5}
    assert notes == (
        'dropped unknown argument "extra"',
        'max_lines: "5" read as 5',
        "mode: dropped null",
        'filled the default of argument "mode"',
    )
    assert invalid is None


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"mode": "fast"}, 'Missing required argument "path".'),
        (
            {"path": "a.py", "mode": "fast", "max_lines": "many"},
            'Argument "max_lines" must be of type integer, but it is a string.',
        ),
        (
            {"path": "a.py", "mode": "fast", "replace_all": "maybe"},
            'Argument "replace_all" must be of type boolean, but it is a string.',
        ),
        (
            {"path": ["a.py"], "mode": "fast"},
            'Argument "path" must be of type string, but it is an array.',
        ),
        ({"path": "a.py", "mode": "slow"}, 'Argument "mode" must be one of: "fast", "full".'),
        (
            {"path": "a.py", "mode": "fast", "edits": [{}]},
            'Missing required argument "line" in "edits[0]".',
        ),
        (
            {"path": "a.py", "mode": "fast", "timeout_s": "soon"},
            'Argument "timeout_s" must be of type number or null, but it is a string.',
        ),
    ],
)
def test_what_cannot_be_fixed_is_invalid_and_names_the_field(
    args: dict[str, JsonValue], message: str
) -> None:
    _, _, invalid = fit_arguments(args, SCHEMA, repair=True)

    assert invalid is not None
    assert (invalid.kind, invalid.message) == ("invalid_arguments", message)


BOUNDED: dict[str, JsonValue] = {
    "type": "object",
    "properties": {
        "command": {"type": "string"},
        "timeout_s": {"type": ["number", "null"], "exclusiveMinimum": 0, "default": None},
        "depth": {"type": "integer", "minimum": 1, "default": 2},
        "count": {"type": "integer", "minimum": 1, "maximum": 9},
    },
    "required": ["command"],
    "additionalProperties": False,
}


def test_a_number_outside_its_bounds_takes_the_declared_default() -> None:
    args, notes, invalid = fit_arguments(
        {"command": "ls", "timeout_s": 0, "depth": 0}, BOUNDED, repair=True
    )

    assert args == {"command": "ls", "timeout_s": None, "depth": 2}
    assert notes == (
        "depth: 0 is out of range, used the default",
        "timeout_s: 0 is out of range, used the default",
    )
    assert invalid is None


@pytest.mark.parametrize(
    ("args", "repair", "message"),
    [
        ({"count": 0}, True, 'Argument "count" must be at least 1, but it is 0.'),
        ({"count": 10}, True, 'Argument "count" must be at most 9, but it is 10.'),
        ({"timeout_s": 0}, False, 'Argument "timeout_s" must be greater than 0, but it is 0.'),
    ],
)
def test_a_number_outside_its_bounds_is_invalid_when_no_default_may_replace_it(
    args: dict[str, JsonValue], repair: bool, message: str
) -> None:
    _, notes, invalid = fit_arguments({"command": "ls", **args}, BOUNDED, repair=repair)

    assert notes == ()
    assert invalid is not None
    assert (invalid.kind, invalid.message) == ("invalid_arguments", message)


def test_without_repair_arguments_are_judged_as_written() -> None:
    written: dict[str, JsonValue] = {"path": "a.py", "mode": "fast", "max_lines": "20", "x": 1}

    args, notes, invalid = fit_arguments(written, SCHEMA, repair=False)

    assert args is written
    assert notes == ()
    assert invalid is not None
    assert invalid.message == 'Unknown argument "x".'


def test_a_default_of_the_wrong_type_does_not_loop() -> None:
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": {"depth": {"type": "integer", "default": None}},
        "required": ["depth"],
    }

    args, _, invalid = fit_arguments({}, schema, repair=True)

    assert invalid is not None
    assert invalid.kind == "invalid_arguments"
    assert args in ({}, {"depth": None})


_VALUES: dict[str, st.SearchStrategy[JsonValue]] = {
    "string": st.text(max_size=8),
    "integer": st.integers(-1000, 1000),
    "number": st.integers(-1000, 1000) | st.floats(-1000, 1000, allow_nan=False),
    "boolean": st.booleans(),
    "null": st.none(),
    "array": st.lists(st.text(max_size=4), max_size=3),
}


@st.composite
def schemas_with_valid_arguments(
    draw: st.DrawFn,
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    """An object schema like a tool's, and arguments that are valid under it."""
    names = draw(st.lists(st.text("abcdefgh_", min_size=1, max_size=6), unique=True, max_size=5))
    properties: dict[str, JsonValue] = {}
    required: list[JsonValue] = []
    args: dict[str, JsonValue] = {}
    for name in names:
        type_name = draw(st.sampled_from(sorted(_VALUES)))
        properties[name] = {"type": type_name, "default": draw(_VALUES[type_name])}
        is_required = draw(st.booleans())
        if is_required:
            required.append(name)
        if is_required or draw(st.booleans()):
            args[name] = draw(_VALUES[type_name])
    schema: dict[str, JsonValue] = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    return schema, args


@given(schemas_with_valid_arguments(), st.booleans())
def test_arguments_that_are_already_valid_pass_through_unchanged(
    case: tuple[dict[str, JsonValue], dict[str, JsonValue]], repair: bool
) -> None:
    schema, args = case
    before = copy.deepcopy(args)

    result, notes, invalid = fit_arguments(args, schema, repair=repair)

    assert result is args
    assert args == before
    assert (notes, invalid) == ((), None)

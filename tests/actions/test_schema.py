"""The JSON action schema: one branch per tool, the final answer, and grounding enums."""

from __future__ import annotations

import json
import re

import jsonschema
import pytest
from pydantic import JsonValue

from singletree.actions.schema import (
    MAX_ENUM_VALUES,
    MAX_FORCED_ANSWER_CHARS,
    MAX_THOUGHT_CHARS,
    THOUGHT_PATTERN,
    action_schema,
)
from singletree.protocols import ToolSpec

THOUGHT: dict[str, JsonValue] = {
    "type": "string",
    "maxLength": MAX_THOUGHT_CHARS,
    "pattern": THOUGHT_PATTERN,
}


def _object(value: JsonValue) -> dict[str, JsonValue]:
    assert isinstance(value, dict)
    return value


def _branches(schema: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    branches = schema["oneOf"]
    assert isinstance(branches, list)
    return [_object(branch) for branch in branches]


def _path_schema(schema: dict[str, JsonValue], tool: str) -> dict[str, JsonValue]:
    for branch in _branches(schema):
        properties = _object(branch["properties"])
        if properties.get("tool") == {"const": tool}:
            return _object(_object(_object(properties["args"])["properties"])["path"])
    raise AssertionError(f"no branch for {tool}")


def _answer_text(schema: dict[str, JsonValue]) -> JsonValue:
    """What the last branch, the final answer, says about its text."""
    return _object(_branches(schema)[-1]["properties"])["final"]


def _declared_path(tools: tuple[ToolSpec, ...], tool: str) -> dict[str, JsonValue]:
    """What the tool's own spec says about its `path` parameter."""
    spec = next(spec for spec in tools if spec.name == tool)
    return _object(_object(spec.parameters["properties"])["path"])


def test_one_branch_per_tool_then_the_final_answer(tools: tuple[ToolSpec, ...]) -> None:
    schema, grounded = action_schema(tools, {})
    *tool_branches, final = _branches(schema)

    assert grounded == 0
    assert list(schema) == ["oneOf"]
    assert len(tool_branches) == len(tools)
    for branch, spec in zip(tool_branches, tools, strict=True):
        assert branch == {
            "type": "object",
            "properties": {
                "thought": THOUGHT,
                "tool": {"const": spec.name},
                "args": spec.parameters,
            },
            "required": ["thought", "tool", "args"],
            "additionalProperties": False,
        }
        assert list(_object(branch["properties"])) == ["thought", "tool", "args"]
    assert final == {
        "type": "object",
        "properties": {
            "thought": THOUGHT,
            "final": {"type": "string"},
        },
        "required": ["thought", "final"],
        "additionalProperties": False,
    }
    assert list(_object(final["properties"])) == ["thought", "final"]


def test_the_final_answer_is_there_even_without_tools() -> None:
    schema, grounded = action_schema((), {"file": ("a.py",)})

    assert grounded == 0
    assert [branch["required"] for branch in _branches(schema)] == [["thought", "final"]]


def test_the_answer_of_a_step_that_may_only_answer_is_bounded() -> None:
    schema, _ = action_schema((), {}, final_only=True)
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)

    (answer,) = _branches(schema)
    assert list(_object(answer["properties"])) == ["thought", "final"]
    assert _answer_text(schema) == {"type": "string", "maxLength": MAX_FORCED_ANSWER_CHARS}
    longest = "x" * MAX_FORCED_ANSWER_CHARS
    assert validator.is_valid({"thought": "t.", "final": longest})
    assert not validator.is_valid({"thought": "t.", "final": longest + "x"})


def test_the_answer_of_a_normal_step_is_not_bounded(tools: tuple[ToolSpec, ...]) -> None:
    schema, _ = action_schema(tools, {})

    assert _answer_text(schema) == {"type": "string"}


def test_a_session_without_tools_does_not_have_its_answer_bounded() -> None:
    schema, _ = action_schema((), {})

    assert _answer_text(schema) == {"type": "string"}


def test_the_schema_accepts_actions_and_rejects_everything_else(
    tools: tuple[ToolSpec, ...],
) -> None:
    schema, _ = action_schema(tools, {"file": ("a.py",)})
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)

    assert validator.is_valid({"thought": "t.", "tool": "read_file", "args": {"path": "a.py"}})
    assert validator.is_valid({"thought": "t.", "final": "done"})
    assert not validator.is_valid({"thought": "t.", "tool": "read_file", "args": {"path": "b.py"}})
    assert not validator.is_valid({"thought": "t.", "tool": "nope", "args": {}})
    assert not validator.is_valid({"tool": "run", "args": {"command": "ls"}})
    assert not validator.is_valid({"thought": "t.", "final": "done", "tool": "run"})
    endless = "x" * MAX_THOUGHT_CHARS + "."
    assert validator.is_valid({"thought": endless[1:], "final": "done"})
    assert not validator.is_valid({"thought": endless, "final": "done"})
    assert not validator.is_valid({"thought": endless, "tool": "run", "args": {"command": "ls"}})


def _as_written(thought: str) -> str:
    """The JSON text a model writes between the quotes for `thought`."""
    return json.dumps(thought, ensure_ascii=False)[1:-1]


@pytest.mark.parametrize(
    "thought",
    [
        "I will read `durations.py` first.",
        "The test expects parse_duration('1h30m') to give 5400!",
        'The test expects parse_duration("1h30m") to give 5400.',
        "The lines that count:\n- line 13\n- line 27\nThat is 2.",
        "The path is C:\\temp\\a.txt.",
        "Is the file there?",
        ".",
    ],
)
def test_a_thought_that_ends_a_sentence_fits_the_pattern(thought: str) -> None:
    """Quotes and line breaks are in it as JSON writes them, escaped."""
    assert re.fullmatch(THOUGHT_PATTERN, _as_written(thought))


@pytest.mark.parametrize(
    "written",
    [
        "",
        "The test expects parse_duration(",
        'The test expects parse_duration("1h30m").',
        "A line break as it is.\nThe second line.",
        "An escape that JSON does not have: \\x41.",
        "It ends with a backslash.\\",
        'It ends in a quote that is escaped: \\"',
    ],
)
def test_a_thought_cannot_stop_in_the_middle_or_hold_a_bare_double_quote(written: str) -> None:
    """Under the schema a bare double quote closes the string, so the grammar has none
    except where a sentence has ended. `written` is the text between the quotes."""
    assert not re.fullmatch(THOUGHT_PATTERN, written)


def test_the_pattern_bounds_the_thought() -> None:
    longest = "x" * (MAX_THOUGHT_CHARS - 1) + "."

    assert re.fullmatch(THOUGHT_PATTERN, longest)
    assert not re.fullmatch(THOUGHT_PATTERN, "x" + longest)


def test_reference_parameters_get_an_enum_of_the_live_values(tools: tuple[ToolSpec, ...]) -> None:
    refs = {"file": ("a.py", "b.py", "a.py"), "dir": ("src",)}

    schema, grounded = action_schema(tools, refs)

    assert grounded == 2
    for grounded_tool in ("read_file", "edit_file"):
        declared = _declared_path(tools, grounded_tool)
        assert _path_schema(schema, grounded_tool) == {**declared, "enum": ["a.py", "b.py"]}
        assert "enum" not in declared
    for free_tool in ("write_file", "list_files"):
        assert _path_schema(schema, free_tool) == _declared_path(tools, free_tool)


@pytest.mark.parametrize(
    ("count", "grounded"), [(0, 0), (1, 2), (MAX_ENUM_VALUES, 2), (MAX_ENUM_VALUES + 1, 0)]
)
def test_enums_are_used_only_for_1_to_150_live_values(
    tools: tuple[ToolSpec, ...], count: int, grounded: int
) -> None:
    assert MAX_ENUM_VALUES == 150
    refs = {"file": tuple(f"src/file_{n}.py" for n in range(count))}

    schema, counted = action_schema(tools, refs)

    assert counted == grounded
    assert ("enum" in _path_schema(schema, "read_file")) is bool(grounded)


def test_a_reference_parameter_the_schema_does_not_declare_is_skipped(
    read_file: ToolSpec,
) -> None:
    odd = read_file.model_copy(update={"ref_params": {"target": "file"}})

    schema, grounded = action_schema((odd,), {"file": ("a.py",)})

    assert grounded == 0
    assert _path_schema(schema, "read_file") == _declared_path((read_file,), "read_file")

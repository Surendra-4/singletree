"""The registry and the six specs: what every prompt shows the model."""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator
from pydantic_core import PydanticUndefined

from singletree.events import SessionConfig
from singletree.protocols import ToolContext, ToolOutput, ToolSpec
from singletree.tools import builtin_registry
from singletree.tools.base import Args, BuiltinTool

NAMES = ["list_files", "read_file", "search", "write_file", "edit_file", "run"]


def test_the_six_tools_come_in_the_fixed_order() -> None:
    registry = builtin_registry()

    assert [spec.name for spec in registry.specs(SessionConfig())] == NAMES


def test_allowed_tools_keep_the_fixed_order_and_unknown_names_are_ignored() -> None:
    registry = builtin_registry()

    named = SessionConfig(tools=("run", "nope", "read_file"))

    assert [spec.name for spec in registry.specs(named)] == ["read_file", "run"]
    assert registry.specs(SessionConfig(tools=())) == []


def _extra(name: str, *, mutating: bool = False) -> BuiltinTool[Args]:
    async def answer(args: Args, ctx: ToolContext) -> ToolOutput:
        return ToolOutput(ok=True, output="")

    spec = ToolSpec(name=name, description="", parameters={"type": "object"}, mutating=mutating)
    return BuiltinTool(spec, Args, answer)


def test_an_added_tool_is_offered_only_to_the_sessions_that_ask_for_it() -> None:
    registry = builtin_registry()
    registry.add([_extra("fetch")], lambda config: config.system_prompt == "online")
    asking = SessionConfig(system_prompt="online")

    assert [spec.name for spec in registry.specs(asking)] == NAMES
    assert registry.added(SessionConfig()) == []
    assert [spec.name for spec in registry.added(asking)] == ["fetch"]
    assert registry.get("fetch") is not None


def test_a_session_that_names_its_tools_gets_an_added_tool_only_by_naming_it() -> None:
    registry = builtin_registry()
    registry.add([_extra("fetch")], lambda config: True)

    only_run = SessionConfig(tools=("run",))
    both = SessionConfig(tools=("fetch", "run"))

    assert [spec.name for spec in registry.specs(only_run)] == ["run"]
    assert registry.added(only_run) == []
    assert [spec.name for spec in registry.specs(both)] == ["run"]
    assert [spec.name for spec in registry.added(both)] == ["fetch"]


def test_a_second_tool_of_a_name_is_refused() -> None:
    registry = builtin_registry()

    with pytest.raises(ValueError, match="two tools are named run"):
        registry.add([_extra("run")], lambda config: True)


def test_get_finds_a_tool_by_name() -> None:
    registry = builtin_registry()

    for name in NAMES:
        tool = registry.get(name)
        assert tool is not None
        assert tool.spec.name == name
    assert registry.get("delete_everything") is None


def test_flags_and_reference_parameters() -> None:
    specs = {spec.name: spec for spec in builtin_registry().specs(SessionConfig())}

    assert {name: (spec.mutating, spec.idempotent) for name, spec in specs.items()} == {
        "list_files": (False, True),
        "read_file": (False, True),
        "search": (False, True),
        "write_file": (True, True),
        "edit_file": (True, False),
        "run": (True, False),
    }
    assert {name: spec.ref_params for name, spec in specs.items() if spec.ref_params} == {
        "read_file": {"path": "file"},
        "edit_file": {"path": "file"},
    }


def test_arguments_and_defaults_are_as_documented() -> None:
    properties = {
        spec.name: {
            name: schema.get("default", "required")
            for name, schema in spec.parameters["properties"].items()
        }
        for spec in builtin_registry().specs(SessionConfig())
    }

    assert properties == {
        "list_files": {"path": ".", "depth": 2},
        "read_file": {"path": "required", "start_line": 1, "max_lines": 200},
        "search": {"pattern": "required", "path": ".", "glob": None, "max_results": 50},
        "write_file": {"path": "required", "content": "required"},
        "edit_file": {
            "path": "required",
            "old_text": "required",
            "new_text": "required",
            "replace_all": False,
        },
        "run": {"command": "required", "timeout_s": None},
    }


@pytest.mark.parametrize("name", NAMES)
def test_the_schema_shown_to_the_model_matches_what_the_tool_accepts(name: str) -> None:
    tool = builtin_registry().get(name)
    assert isinstance(tool, BuiltinTool)
    schema = tool.spec.parameters
    fields = tool.args.model_fields

    Draft202012Validator.check_schema(schema)
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert list(schema["properties"]) == list(fields)
    assert schema["required"] == [name for name, field in fields.items() if field.is_required()]
    for field_name, field in fields.items():
        described = schema["properties"][field_name]
        assert described["description"]
        if not field.is_required():
            assert field.default is not PydanticUndefined
            assert described["default"] == field.default
            Draft202012Validator(described).validate(field.default)


def test_the_tool_part_of_the_prompt_stays_small() -> None:
    specs = builtin_registry().specs(SessionConfig())
    shown = json.dumps([[spec.name, spec.description, spec.parameters] for spec in specs])

    assert all(len(spec.description) <= 160 for spec in specs)
    assert len(shown) < 4000


def test_only_a_mutating_built_in_tool_or_an_unknown_one_can_have_changed_the_workspace() -> None:
    registry = builtin_registry()
    registry.add([_extra("send", mutating=True)], lambda config: True)

    nothing: set[str] = set()
    assert registry.writes_workspace("write_file", nothing)
    assert not registry.writes_workspace("read_file", nothing)
    assert not registry.writes_workspace("send", nothing)  # it changes things, somewhere else
    assert registry.writes_workspace("teleport", nothing)  # nothing says what such a call did
    # A tool this server does not have, which the log records as offered, is none of the six.
    assert not registry.writes_workspace("teleport", {"teleport"})
    assert registry.writes_workspace("run", {"run"})  # no log changes what a built-in tool is

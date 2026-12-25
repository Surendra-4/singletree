"""The registry and the six specs: what every prompt shows the model."""

from __future__ import annotations

import json

import pytest
from jsonschema import Draft202012Validator
from pydantic_core import PydanticUndefined

from singletree.tools import builtin_registry
from singletree.tools.base import BuiltinTool

NAMES = ["list_files", "read_file", "search", "write_file", "edit_file", "run"]


def test_the_six_tools_come_in_the_fixed_order() -> None:
    registry = builtin_registry()

    assert [spec.name for spec in registry.specs()] == NAMES
    assert [spec.name for spec in registry.specs(None)] == NAMES


def test_allowed_tools_keep_the_fixed_order_and_unknown_names_are_ignored() -> None:
    registry = builtin_registry()

    assert [spec.name for spec in registry.specs(["run", "nope", "read_file"])] == [
        "read_file",
        "run",
    ]
    assert registry.specs([]) == []


def test_get_finds_a_tool_by_name() -> None:
    registry = builtin_registry()

    for name in NAMES:
        tool = registry.get(name)
        assert tool is not None
        assert tool.spec.name == name
    assert registry.get("delete_everything") is None


def test_flags_and_reference_parameters() -> None:
    specs = {spec.name: spec for spec in builtin_registry().specs()}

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
        for spec in builtin_registry().specs()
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
    specs = builtin_registry().specs()
    shown = json.dumps([[spec.name, spec.description, spec.parameters] for spec in specs])

    assert all(len(spec.description) <= 160 for spec in specs)
    assert len(shown) < 4000

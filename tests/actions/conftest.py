"""The six built-in tools as the step runner sees them, without their implementations."""

from __future__ import annotations

import pytest
from pydantic import JsonValue

from singletree.protocols import ToolSpec


def _spec(
    name: str,
    properties: dict[str, JsonValue],
    required: list[str],
    *,
    ref_params: dict[str, str] | None = None,
    mutating: bool = False,
) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"The {name} tool.",
        parameters={
            "type": "object",
            "properties": properties,
            "required": [*required],
            "additionalProperties": False,
        },
        ref_params=ref_params or {},
        mutating=mutating,
    )


@pytest.fixture
def tools() -> tuple[ToolSpec, ...]:
    return (
        _spec(
            "list_files",
            {
                "path": {"type": "string", "default": "."},
                "depth": {"type": "integer", "default": 2},
            },
            [],
        ),
        _spec(
            "read_file",
            {
                "path": {"type": "string"},
                "start_line": {"type": "integer", "default": 1},
                "max_lines": {"type": "integer", "default": 200},
            },
            ["path"],
            ref_params={"path": "file"},
        ),
        _spec(
            "search",
            {
                "pattern": {"type": "string"},
                "path": {"type": "string", "default": "."},
                "glob": {"type": ["string", "null"], "default": None},
                "max_results": {"type": "integer", "default": 50},
            },
            ["pattern"],
        ),
        _spec(
            "write_file",
            {"path": {"type": "string"}, "content": {"type": "string"}},
            ["path", "content"],
            mutating=True,
        ),
        _spec(
            "edit_file",
            {
                "path": {"type": "string"},
                "old_text": {"type": "string"},
                "new_text": {"type": "string"},
                "replace_all": {"type": "boolean", "default": False},
            },
            ["path", "old_text", "new_text"],
            ref_params={"path": "file"},
            mutating=True,
        ),
        _spec(
            "run",
            {"command": {"type": "string"}, "timeout_s": {"type": ["number", "null"]}},
            ["command"],
            mutating=True,
        ),
    )


@pytest.fixture
def read_file(tools: tuple[ToolSpec, ...]) -> ToolSpec:
    return tools[1]

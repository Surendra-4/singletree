"""Builds the JSON Schema of one action in the `json` protocol.

The schema is a `oneOf` with one branch per tool and a last branch for the final answer. Every
branch starts with `thought`, so a server that decodes under the schema makes the model reason
before it commits to a tool. With live references, a reference parameter becomes an `enum` of
them: the model then cannot name a file that does not exist.
"""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import JsonValue

from singletree.protocols import RefTable, ToolSpec

MAX_ENUM_VALUES = 150  # a longer enum makes the grammar slow to build and to decode under
# A small model sometimes cannot stop thinking: in one run of the bench Qwen3.5-0.8B spent the
# whole output limit on `thought` in 13 of 378 steps, and each of those steps was lost. Under
# the schema the string has to close here, so the action still fits. Two sentences need about
# 300 characters. Measured on llama.cpp b13368: the bound holds and costs no decoding speed.
MAX_THOUGHT_CHARS = 600
# Bounds `final` only in the step that the stall guard took the tools from. Of Qwen3.5-0.8B's
# 14 answers there, the 8 that ended on their own were 40 to 254 characters long; the other 6
# repeated themselves up to the output limit, 3,241 to 4,843 characters.
MAX_FORCED_ANSWER_CHARS = 1000

_THOUGHT: dict[str, JsonValue] = {"type": "string", "maxLength": MAX_THOUGHT_CHARS}
_FINAL_ANSWER: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"thought": _THOUGHT, "final": {"type": "string"}},
    "required": ["thought", "final"],
    "additionalProperties": False,
}
_FORCED_ANSWER: dict[str, JsonValue] = {
    **_FINAL_ANSWER,
    "properties": {
        "thought": _THOUGHT,
        "final": {"type": "string", "maxLength": MAX_FORCED_ANSWER_CHARS},
    },
}


def action_schema(
    tools: Sequence[ToolSpec], refs: RefTable, *, final_only: bool = False
) -> tuple[dict[str, JsonValue], int]:
    """The schema, and how many parameters were restricted to live references.

    Pass an empty `refs` to leave every parameter as the tool declares it. `final_only` marks
    the step that was asked for the final answer, whose text is bounded.
    """
    branches: list[JsonValue] = []
    grounded = 0
    for spec in tools:
        parameters, restricted = _grounded_parameters(spec, refs)
        grounded += restricted
        branches.append(
            {
                "type": "object",
                "properties": {
                    "thought": _THOUGHT,
                    "tool": {"const": spec.name},
                    "args": parameters,
                },
                "required": ["thought", "tool", "args"],
                "additionalProperties": False,
            }
        )
    return {"oneOf": [*branches, _FORCED_ANSWER if final_only else _FINAL_ANSWER]}, grounded


def _grounded_parameters(spec: ToolSpec, refs: RefTable) -> tuple[dict[str, JsonValue], int]:
    properties = spec.parameters.get("properties")
    if not isinstance(properties, dict):
        return spec.parameters, 0
    restricted: dict[str, JsonValue] = {}
    for param, kind in spec.ref_params.items():
        declared = properties.get(param)
        values = list(dict.fromkeys(refs.get(kind, ())))
        if isinstance(declared, dict) and 1 <= len(values) <= MAX_ENUM_VALUES:
            restricted[param] = {**declared, "enum": [*values]}
    if not restricted:
        return spec.parameters, 0
    return {**spec.parameters, "properties": {**properties, **restricted}}, len(restricted)

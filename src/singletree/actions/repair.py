"""Matches a tool name to a real tool and mends arguments until they fit the tool's schema.

Validation is the `jsonschema` package's. Every fix answers one validation error, so arguments
that are already valid are never touched.
"""

from __future__ import annotations

import copy
import math
from collections.abc import Sequence

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from pydantic import JsonValue

from singletree.actions.distance import edit_distance
from singletree.events import ErrorInfo
from singletree.protocols import ToolSpec

_MAX_NAME_DISTANCE = 2
_MAX_FIXES = 32  # a bound, because a schema with a default of the wrong type would loop
_MESSAGE_CHARS = 200
_TYPE_NAMES = {str: "a string", bool: "a boolean", int: "an integer", float: "a number"}
_BOUNDS = {
    "minimum": "at least",
    "exclusiveMinimum": "greater than",
    "maximum": "at most",
    "exclusiveMaximum": "less than",
}


def resolve_tool(
    name: str, tools: Sequence[ToolSpec], *, repair: bool
) -> tuple[ToolSpec | None, tuple[str, ...]]:
    """The tool the model meant, with a note when the name had to be corrected."""
    by_name = {spec.name: spec for spec in tools}
    if name in by_name or not repair:
        return by_name.get(name), ()
    lowered = name.lower()
    same = [spec for spec in tools if spec.name.lower() == lowered]
    if len(same) != 1:
        same = [
            spec
            for spec in tools
            if edit_distance(lowered, spec.name.lower(), _MAX_NAME_DISTANCE) is not None
        ]
    if len(same) != 1:
        return None, ()
    return same[0], (f'tool name "{name}" read as "{same[0].name}"',)


def unknown_tool(name: str, tools: Sequence[ToolSpec]) -> ErrorInfo:
    available = ", ".join(spec.name for spec in tools) or "none"
    return ErrorInfo(
        kind="unknown_tool", message=f'There is no tool "{name}". Available tools: {available}.'
    )


def fit_arguments(
    args: dict[str, JsonValue], schema: dict[str, JsonValue], *, repair: bool
) -> tuple[dict[str, JsonValue], tuple[str, ...], ErrorInfo | None]:
    """Validate `args` against `schema`, mending what can be mended.

    Returns the arguments to use, one note per fix, and the problem that is left, if any.
    """
    validator = Draft202012Validator(schema)
    notes: list[str] = []
    errors = _errors(validator, args)
    if errors and repair:
        args = copy.deepcopy(args)
        for _ in range(_MAX_FIXES):
            note = next((fix for error in errors if (fix := _fix(args, error)) is not None), None)
            if note is None:
                break
            notes.append(note)
            errors = _errors(validator, args)
    if not errors:
        return args, tuple(notes), None
    return args, tuple(notes), ErrorInfo(kind="invalid_arguments", message=_describe(errors[0]))


def _errors(validator: Draft202012Validator, args: dict[str, JsonValue]) -> list[ValidationError]:
    return sorted(validator.iter_errors(args), key=_field)


def _fix(root: dict[str, JsonValue], error: ValidationError) -> str | None:
    """Mend `root` in place for one validation error and say what was done."""
    path = list(error.absolute_path)
    schema = error.schema
    if not isinstance(schema, dict):
        return None
    target = _at(root, path)
    if error.validator == "additionalProperties" and isinstance(target, dict):
        declared = schema.get("properties", {})
        extra = [key for key in target if key not in declared]
        if "patternProperties" in schema or not extra:
            return None
        for key in extra:
            del target[key]
        return f"dropped unknown {_plural('argument', extra)}"
    if error.validator == "required" and isinstance(target, dict):
        declared = schema.get("properties", {})
        filled: list[str] = []
        for key in schema.get("required", []):
            declaration = declared.get(key)
            if key not in target and isinstance(declaration, dict) and "default" in declaration:
                target[key] = copy.deepcopy(declaration["default"])
                filled.append(key)
        return f"filled the default of {_plural('argument', filled)}" if filled else None
    if error.validator == "type" and path:
        parent, last = _at(root, path[:-1]), path[-1]
        wanted = schema.get("type")
        for type_name in [wanted] if isinstance(wanted, str) else wanted or []:
            coerced = _coerce(target, type_name)
            if coerced is not None:
                _put(parent, last, coerced[0])
                return f"{_field(error)}: {_show(target)} read as {_show(coerced[0])}"
        if target is None and isinstance(parent, dict):
            del parent[str(last)]
            return f"{_field(error)}: dropped null"
    if error.validator in _BOUNDS and path and "default" in schema:
        # A small model fills optional numbers it has no use for (`timeout_s: 0`). The value
        # the tool's author chose is a better reading of that than a refused call.
        default = copy.deepcopy(schema["default"])
        if target != default:
            _put(_at(root, path[:-1]), path[-1], default)
            return f"{_field(error)}: {_show(target)} is out of range, used the default"
    return None


def _coerce(value: JsonValue, type_name: str) -> tuple[JsonValue] | None:
    """The value as the wanted JSON type, in a one-item tuple, or None when it does not convert."""
    if isinstance(value, str):
        text = value.strip()
        if type_name in ("integer", "number"):
            try:
                number = float(text)
            except ValueError:
                return None
            if not math.isfinite(number):
                return None
            if number.is_integer() and not any(mark in text for mark in ".eE"):
                return (int(text),)
            if type_name == "number":
                return (number,)
            return (int(number),) if number.is_integer() else None
        if type_name == "boolean" and text.lower() in ("true", "false"):
            return (text.lower() == "true",)
    if type_name == "array" and isinstance(value, str | int | float | bool):
        return ([value],)
    return None


def _at(root: JsonValue, path: Sequence[str | int]) -> JsonValue:
    node = root
    for step in path:
        if isinstance(node, dict):
            node = node[str(step)]
        elif isinstance(node, list):
            node = node[int(step)]
    return node


def _put(parent: JsonValue, key: str | int, value: JsonValue) -> None:
    if isinstance(parent, dict):
        parent[str(key)] = value
    elif isinstance(parent, list):
        parent[int(key)] = value


def _field(error: ValidationError) -> str:
    """The failing argument as the model would write it, e.g. `edits[0].path`."""
    parts: list[str] = []
    for step in error.absolute_path:
        parts.append(f"[{step}]" if isinstance(step, int) else f".{step}" if parts else step)
    return "".join(parts)


def _describe(error: ValidationError) -> str:
    field = _field(error)
    name = f'Argument "{field}"' if field else "The arguments"
    schema = error.schema if isinstance(error.schema, dict) else {}
    instance = error.instance
    if error.validator == "required" and isinstance(instance, dict):
        missing = [key for key in schema.get("required", []) if key not in instance]
        where = f' in "{field}"' if field else ""
        return f"Missing required {_plural('argument', missing)}{where}."
    if error.validator == "type":
        wanted = schema.get("type")
        expected = wanted if isinstance(wanted, str) else " or ".join(wanted or [])
        return f"{name} must be of type {expected}, but it is {_type_name(instance)}."
    bound = _BOUNDS.get(str(error.validator))
    if bound is not None and isinstance(instance, int | float):
        limit = _show(schema.get(str(error.validator)))
        return f"{name} must be {bound} {limit}, but it is {_show(instance)}."
    if error.validator == "enum":
        allowed = ", ".join(_show(option) for option in schema.get("enum", []))
        return f"{name} must be one of: {allowed}."
    if error.validator == "additionalProperties" and isinstance(instance, dict):
        extra = [key for key in instance if key not in schema.get("properties", {})]
        return f"Unknown {_plural('argument', extra)}."
    return f"{name} is not valid: {error.message[:_MESSAGE_CHARS]}."


def _plural(noun: str, names: Sequence[str]) -> str:
    quoted = ", ".join(f'"{name}"' for name in names)
    return f"{noun} {quoted}" if len(names) == 1 else f"{noun}s {quoted}"


def _type_name(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, list):
        return "an array"
    if isinstance(value, dict):
        return "an object"
    return _TYPE_NAMES.get(type(value), "something else")


def _show(value: JsonValue) -> str:
    """A value as short JSON for a note."""
    if isinstance(value, str):
        return f'"{value}"' if len(value) <= 40 else f'"{value[:40]}..."'
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, list):
        return f"[{', '.join(_show(item) for item in value)}]"
    return str(value)

"""Checks that reference arguments name something the environment has shown to exist."""

from __future__ import annotations

from pydantic import JsonValue

from singletree.actions.distance import edit_distance
from singletree.events import ErrorInfo
from singletree.protocols import RefTable, ToolSpec

_REPLACE_DISTANCE = 2
_SUGGEST_DISTANCE = 4
_MAX_SUGGESTIONS = 5


def ground_arguments(
    args: dict[str, JsonValue], spec: ToolSpec, refs: RefTable, *, repair: bool
) -> tuple[dict[str, JsonValue], tuple[str, ...], ErrorInfo | None]:
    """Hold every reference parameter of `spec` to the live values of its kind.

    A value that is not live is replaced by the one live value within edit distance 2 when
    `repair` is on. Otherwise the call is refused with the nearest live values, so the model's
    next attempt can name something real.
    """
    notes: list[str] = []
    for param, kind in spec.ref_params.items():
        value = args.get(param)
        live = refs.get(kind, ())
        if not isinstance(value, str) or value in live:
            continue
        near = _nearest(value, live)
        replaceable = [name for name, distance in near if distance <= _REPLACE_DISTANCE]
        if repair and len(replaceable) == 1:
            args = {**args, param: replaceable[0]}
            notes.append(f'{param}: "{value}" read as "{replaceable[0]}", the closest known {kind}')
            continue
        suggestions = ", ".join(f'"{name}"' for name, _ in near[:_MAX_SUGGESTIONS])
        if suggestions:
            hint = f"Closest: {suggestions}."
        elif live:
            hint = f"Use a {kind} that a tool result has shown."
        else:
            hint = f"No {kind} is known yet; list what exists first."
        message = f'"{value}" is not a known {kind}. {hint}'
        return args, tuple(notes), ErrorInfo(kind="unknown_reference", message=message)
    return args, tuple(notes), None


def _nearest(value: str, live: tuple[str, ...]) -> list[tuple[str, int]]:
    """Live values close to `value`, nearest first, each with its distance.

    A value that only shares the last path segment counts as just past the distance limit:
    the right file in the wrong directory is the most common miss that spelling cannot catch.
    """
    tail = value.rsplit("/", 1)[-1]
    found: dict[str, int] = {}
    for candidate in live:
        distance = edit_distance(value, candidate, _SUGGEST_DISTANCE)
        if distance is None and candidate.rsplit("/", 1)[-1] == tail:
            distance = _SUGGEST_DISTANCE + 1
        if distance is not None:
            found[candidate] = distance
    return sorted(found.items(), key=lambda item: item[1])

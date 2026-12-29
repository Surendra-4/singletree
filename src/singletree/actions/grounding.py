"""Checks that reference arguments name something that exists."""

from __future__ import annotations

from pydantic import JsonValue

from singletree import urls
from singletree.actions.distance import edit_distance
from singletree.events import ErrorInfo
from singletree.protocols import ExistenceCheck, RefTable, ToolSpec

_REPLACE_DISTANCE = 2
_SUGGEST_DISTANCE = 4
_MAX_SUGGESTIONS = 5
# How to come to know a value of a kind, where listing files is not the way.
_FIND_FIRST = {"note": "find it with recall first"}
_SHOWN_ADDRESS_CHARS = 200


async def ground_arguments(
    args: dict[str, JsonValue],
    spec: ToolSpec,
    refs: RefTable,
    *,
    repair: bool,
    exists: ExistenceCheck | None = None,
    only_addresses: bool = False,
) -> tuple[dict[str, JsonValue], tuple[str, ...], ErrorInfo | None]:
    """Hold every reference parameter of `spec` to a value of its kind that exists.

    A value the reference table holds is accepted. So is one the environment confirms through
    `exists`: the table only knows what tool results have shown, and a file made by a shell
    command or lying below the listing depth is just as real. Only a value that is neither is
    a mistake: it is replaced by the one known value within edit distance 2 when `repair` is
    on, and otherwise the call is refused with the nearest known values, so the model's next
    attempt can name something real.

    A web address (`urls.KIND`) is held differently, because which addresses are fetched is a
    security rule and not a help for the model. The table must hold it, in the compared
    spelling; it is never replaced by a near one; and `only_addresses`, for a session with
    grounding off, holds it all the same.
    """
    notes: list[str] = []
    for param, kind in spec.ref_params.items():
        value = args.get(param)
        known = refs.get(kind, ())
        if kind == urls.KIND:
            if isinstance(value, str) and not _seen(value, known):
                return args, tuple(notes), _unseen(value)
            continue
        if only_addresses or not isinstance(value, str) or value in known:
            continue
        if exists is not None and await exists(kind, value):
            continue
        near = _nearest(value, known)
        replaceable = [name for name, distance in near if distance <= _REPLACE_DISTANCE]
        if repair and len(replaceable) == 1:
            args = {**args, param: replaceable[0]}
            notes.append(f'{param}: "{value}" read as "{replaceable[0]}", the closest known {kind}')
            continue
        suggestions = ", ".join(f'"{name}"' for name, _ in near[:_MAX_SUGGESTIONS])
        if suggestions:
            hint = f"Closest: {suggestions}."
        elif known:
            hint = f"Use a {kind} that a tool result has shown."
        else:
            hint = f"No {kind} is known yet; {_FIND_FIRST.get(kind, 'list what exists first')}."
        problem = (
            f'"{value}" is not a known {kind}.'
            if exists is None
            else f'There is no {kind} "{value}".'
        )
        error = ErrorInfo(kind="unknown_reference", message=f"{problem} {hint}")
        return args, tuple(notes), error
    return args, tuple(notes), None


def _seen(address: str, known: tuple[str, ...]) -> bool:
    try:
        return urls.normalize(address.strip()) in known
    except urls.BadAddress:
        return False


def _unseen(address: str) -> ErrorInfo:
    if len(address) > _SHOWN_ADDRESS_CHARS:
        address = f"{address[:_SHOWN_ADDRESS_CHARS]}..."
    message = (
        f'"{address}" is not an address this session has seen. '
        "Fetch only an address the user gave or a tool showed you."
    )
    return ErrorInfo(kind="unknown_reference", message=message)


def _nearest(value: str, known: tuple[str, ...]) -> list[tuple[str, int]]:
    """Known values close to `value`, nearest first, each with its distance.

    A value that only shares the last path segment counts as just past the distance limit:
    the right file in the wrong directory is the most common miss that spelling cannot catch.
    """
    tail = value.rsplit("/", 1)[-1]
    found: dict[str, int] = {}
    for candidate in known:
        distance = edit_distance(value, candidate, _SUGGEST_DISTANCE)
        if distance is None and candidate.rsplit("/", 1)[-1] == tail:
            distance = _SUGGEST_DISTANCE + 1
        if distance is not None:
            found[candidate] = distance
    return sorted(found.items(), key=lambda item: item[1])

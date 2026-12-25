"""Finds tool calls a model wrote as text instead of through the tool-call channel.

Three forms are read: `<tool_call>{"name": ..., "arguments": {...}}</tool_call>`,
`<function=name>...</function>` whose body is a JSON object or `<parameter=key>value</parameter>`
pairs, and a JSON object with `name` and `arguments` in a code fence or as the whole text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pydantic import JsonValue

from singletree.actions.jsonfix import read_object

_TOOL_CALL = re.compile(r"<tool_call>(.*?)(?:</tool_call>|\Z)", re.DOTALL)
_FUNCTION = re.compile(r"<function=([^>\s]+)>(.*?)(?:</function>|\Z)", re.DOTALL)
_PARAMETER = re.compile(r"<parameter=([^>\s]+)>\n?(.*?)\n?</parameter>", re.DOTALL)
_FENCED = re.compile(r"```[\w-]*\s*\n(.*?)```", re.DOTALL)
_ARGUMENT_KEYS = ("arguments", "parameters")


@dataclass(frozen=True, slots=True)
class TextCall:
    name: str
    args: dict[str, JsonValue]
    notes: tuple[str, ...]


def has_call_markup(text: str) -> bool:
    """True when the text holds a tag that only an attempted tool call would contain."""
    return "<tool_call>" in text or "<function=" in text


def recover_calls(text: str, *, allow_cutoff: bool) -> tuple[tuple[TextCall, ...], str]:
    """The calls found in `text`, and the text that is left without them.

    A block that cannot be read is left in the text. No calls means the text is not, or not
    readably, a tool call.
    """
    for pattern, form in ((_TOOL_CALL, "<tool_call>"), (_FUNCTION, "<function=...>")):
        calls, rest = _take(text, pattern, form, allow_cutoff)
        if calls:
            return calls, rest
    calls, rest = _take(text, _FENCED, "a fenced JSON object", allow_cutoff)
    if calls:
        return calls, rest
    if text.lstrip().startswith("{"):
        call = _read_block(text, "a JSON object", allow_cutoff)
        if call is not None:
            return (call,), ""
    return (), text


def _take(
    text: str, pattern: re.Pattern[str], form: str, allow_cutoff: bool
) -> tuple[tuple[TextCall, ...], str]:
    calls: list[TextCall] = []
    kept: list[str] = []
    position = 0
    for match in pattern.finditer(text):
        body = match[0] if pattern is _FUNCTION else match[1]
        call = _read_block(body, form, allow_cutoff)
        if call is None:
            continue
        calls.append(call)
        kept.append(text[position : match.start()])
        position = match.end()
    kept.append(text[position:])
    return tuple(calls), "".join(kept).strip()


def _read_block(body: str, form: str, allow_cutoff: bool) -> TextCall | None:
    note = f"read a tool call written as text ({form})"
    function = _FUNCTION.search(body)
    if function is not None:
        name, inner = function[1], function[2]
        parameters = _PARAMETER.findall(inner)
        if parameters:
            return TextCall(name, dict(parameters), (note,))
        if not inner.strip():
            return TextCall(name, {}, (note,))
        try:
            args, fixes = read_object(inner, repair=True, allow_cutoff=allow_cutoff)
        except ValueError:
            return None
        return TextCall(name, args, (note, *fixes))
    try:
        block, fixes = read_object(body, repair=True, allow_cutoff=allow_cutoff)
    except ValueError:
        return None
    name = block.get("name")
    written = next((block[key] for key in _ARGUMENT_KEYS if key in block), None)
    if not isinstance(name, str) or not isinstance(written, dict):
        return None
    return TextCall(name, written, (note, *fixes))

"""Turns what the model sent into a Step whose calls are repaired, validated and grounded.

With `features.repair` off nothing the model wrote is changed: output that is not exactly an
action comes back as `parse_error`, and a call that does not fit its tool comes back `invalid`.
That goes for a final answer the output limit cut short as well: with repair on, what arrived
of it is the answer.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pydantic import JsonValue

from singletree.actions.grounding import ground_arguments
from singletree.actions.jsonfix import read_cut_member, read_object
from singletree.actions.repair import fit_arguments, resolve_tool, unknown_tool
from singletree.actions.textcalls import has_call_markup, recover_calls
from singletree.events import ErrorInfo, Features, FinishReason, ProposedCall, ToolCall
from singletree.protocols import ExistenceCheck, ModelResult, RefTable, Step, ToolSpec

_ARGUMENT_KEYS = ("args", "arguments", "parameters")
_ACTION_KEYS = ("thought", "tool", "name", "final", *_ARGUMENT_KEYS)
_ACTION_SHAPE = (
    'Reply with one JSON object: {"thought": "...", "tool": "<name>", "args": {...}} '
    'or {"thought": "...", "final": "<answer>"}.'
)
_CUT_OFF = "it was cut off at the output limit, so write less in one reply"
_UNREADABLE_CALL = (
    "The reply looks like a tool call written as text, and it could not be read. "
    "Call the tool again through the tool-call interface."
)


@dataclass(frozen=True, slots=True)
class _Final:
    thought: str
    text: str


@dataclass(frozen=True, slots=True)
class _ToolUse:
    thought: str
    name: str
    args: JsonValue
    notes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReplyReader:
    tools: Sequence[ToolSpec]
    refs: RefTable
    features: Features
    new_call_id: Callable[[], str]
    exists: ExistenceCheck | None = None  # asks the environment; None checks the table alone

    async def read_native(self, result: ModelResult) -> Step:
        """Read a reply to a request that offered `tools`."""
        allow_cutoff = result.finish_reason != "length"
        if result.tool_calls:
            calls = tuple(
                [
                    await self._from_text(call.name, call.arguments, allow_cutoff)
                    for call in result.tool_calls
                ]
            )
            return _step(result, text=result.text, reasoning=result.reasoning, calls=calls)
        if self.features.repair:
            found, rest = recover_calls(result.text, allow_cutoff=allow_cutoff)
            if found:
                calls = tuple(
                    [await self._propose(call.name, call.args, call.notes) for call in found]
                )
                return _step(
                    result, text=rest, reasoning=result.reasoning, calls=calls, raw=result.text
                )
        problem = None
        if has_call_markup(result.text):
            problem = ErrorInfo(kind="parse_error", message=_UNREADABLE_CALL)
        return _step(result, text=result.text, reasoning=result.reasoning, parse_error=problem)

    async def read_json(self, result: ModelResult) -> Step:
        """Read a reply that should be one JSON action."""
        allow_cutoff = result.finish_reason != "length"
        raw = result.text
        action: _Final | _ToolUse
        try:
            action = self._read_action(raw, allow_cutoff)
        except ValueError as exc:
            cut_final = None if allow_cutoff or not self.features.repair else _cut_final(raw)
            if cut_final is None:
                return _unreadable(result, str(exc) if allow_cutoff else _CUT_OFF)
            action = cut_final
        reasoning = "\n\n".join(part for part in (result.reasoning, action.thought) if part)
        if isinstance(action, _Final):
            return _step(result, text=action.text, reasoning=reasoning, raw=raw)
        if isinstance(action.args, dict):
            call = await self._propose(action.name, action.args, action.notes)
        else:
            not_an_object = ErrorInfo(
                kind="invalid_arguments", message='"args" must be a JSON object.'
            )
            call = await self._propose(action.name, {}, action.notes, not_an_object)
        return _step(result, reasoning=reasoning, calls=(call,), raw=raw)

    def _read_action(self, raw: str, allow_cutoff: bool) -> _Final | _ToolUse:
        if not raw.strip():
            raise ValueError("the reply is empty")
        repair = self.features.repair
        if repair and has_call_markup(raw):
            found, rest = recover_calls(raw, allow_cutoff=allow_cutoff)
            if not found:
                raise ValueError("the tool call in it is not readable")
            notes = found[0].notes
            if len(found) > 1:
                notes = (*notes, "kept the first of several tool calls")
            return _ToolUse(rest, found[0].name, found[0].args, notes)
        action, notes = read_object(raw, repair=repair, allow_cutoff=allow_cutoff)
        thought = action.get("thought")
        thought = thought if isinstance(thought, str) else ""
        tool, named, final = action.get("tool"), action.get("name"), action.get("final")
        if not repair:
            if isinstance(tool, str) and "args" in action and "final" not in action:
                return _ToolUse(thought, tool, action["args"], ())
            if isinstance(final, str) and "tool" not in action:
                return _Final(thought, final)
            raise ValueError('the object has neither "tool" with "args" nor "final"')
        argument_key = next((key for key in _ARGUMENT_KEYS if key in action), None)
        if not (isinstance(tool, str) and tool):
            if isinstance(named, str) and named and argument_key is not None:
                tool = named
                notes = (*notes, 'read "name" as "tool"')
            elif isinstance(final, str):
                return _Final(thought, final)
            elif final is not None:
                return _Final(thought, json.dumps(final, ensure_ascii=False))
            else:
                raise ValueError('the object has neither "tool" nor "final"')
        if argument_key is None:
            args: JsonValue = {
                key: value for key, value in action.items() if key not in _ACTION_KEYS
            }
            if args:
                notes = (*notes, 'gathered the arguments written beside "tool"')
        else:
            args = action[argument_key]
            if argument_key != "args":
                notes = (*notes, f'read "{argument_key}" as "args"')
        return _ToolUse(thought, tool, args, notes)

    async def _from_text(self, name: str, arguments: str, allow_cutoff: bool) -> ProposedCall:
        """A call whose arguments are still the text the model wrote."""
        repair = self.features.repair
        if repair and not arguments.strip():
            return await self._propose(name, {}, ("read empty arguments as {}",))
        try:
            args, notes = read_object(arguments, repair=repair, allow_cutoff=allow_cutoff)
        except ValueError as exc:
            reason = str(exc) if allow_cutoff else "they were cut off at the output limit"
            not_json = ErrorInfo(
                kind="invalid_arguments", message=f"The arguments are not a JSON object: {reason}."
            )
            return await self._propose(name, {}, (), not_json)
        return await self._propose(name, args, notes)

    async def _propose(
        self,
        name: str,
        args: dict[str, JsonValue],
        notes: tuple[str, ...],
        invalid: ErrorInfo | None = None,
    ) -> ProposedCall:
        """Match the name to a tool, fit the arguments to its schema, check its references."""
        repair = self.features.repair
        spec, name_notes = resolve_tool(name, self.tools, repair=repair)
        if spec is None:
            return ProposedCall(
                call=ToolCall(call_id=self.new_call_id(), name=name, args=args),
                repairs=notes,
                invalid=unknown_tool(name, self.tools),
            )
        notes = (*notes, *name_notes)
        if invalid is None:
            args, fixes, invalid = fit_arguments(args, spec.parameters, repair=repair)
            notes = (*notes, *fixes)
        if invalid is None:
            args, fixes, invalid = await ground_arguments(
                args,
                spec,
                self.refs,
                repair=repair,
                exists=self.exists,
                only_addresses=self.features.grounding == "off",
            )
            notes = (*notes, *fixes)
        return ProposedCall(
            call=ToolCall(call_id=self.new_call_id(), name=spec.name, args=args),
            repairs=notes,
            invalid=invalid,
        )


def _unreadable(result: ModelResult, reason: str) -> Step:
    """The step for a reply that is no JSON action, with advice the model can follow."""
    message = f"The reply could not be read as a JSON action: {reason}. {_ACTION_SHAPE}"
    return _step(
        result,
        reasoning=result.reasoning,
        raw=result.text or None,
        parse_error=ErrorInfo(kind="parse_error", message=message),
    )


def _cut_final(raw: str) -> _Final | None:
    """The final answer of a reply that the output limit cut inside that answer: what arrived
    of it is the answer, and the step's `finish_reason` says that it was cut.

    A person can read the beginning of an answer, and a run that ends on it has more to show
    than one that ends on an unreadable reply. None for a reply cut anywhere else, and for one
    that names a tool: a tool call cut short is never run.
    """
    found = read_cut_member(raw, "final")
    if found is None:
        return None
    before, text = found
    if not text.strip() or any(key in before for key in ("tool", "name", *_ARGUMENT_KEYS)):
        return None
    thought = before.get("thought")
    return _Final(thought if isinstance(thought, str) else "", text)


def _step(
    result: ModelResult,
    *,
    text: str = "",
    reasoning: str = "",
    calls: tuple[ProposedCall, ...] = (),
    raw: str | None = None,
    parse_error: ErrorInfo | None = None,
) -> Step:
    finish: FinishReason = "tool_calls" if calls else "stop"
    return Step(
        text=text,
        reasoning=reasoning,
        calls=calls,
        finish_reason="length" if result.finish_reason == "length" else finish,
        usage=result.usage,
        ttft_ms=result.ttft_ms,
        total_ms=result.total_ms,
        raw=raw if raw != text else None,
        parse_error=parse_error,
    )

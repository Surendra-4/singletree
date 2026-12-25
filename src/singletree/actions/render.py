"""Turns the transcript into chat messages for either action protocol.

Three rules hold in both protocols, because chat templates of small models break without them:
user-role messages that follow each other are merged into one, a tool call is only shown
together with its result, and a result with no call before it (a harness call, a call cut by
compaction) becomes a user message.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Literal

from pydantic import JsonValue

from singletree.protocols import (
    AssistantStep,
    ChatMessage,
    HarnessNote,
    ToolOutcome,
    TranscriptItem,
    UserTurn,
)

TOOL_RESULT_PREFIX = "Tool result"
HARNESS_PREFIX = "[harness]"
_ELIDED = "[output removed to save context; call the tool again if you need it]"


def render_messages(
    transcript: Sequence[TranscriptItem], protocol: Literal["native", "json"]
) -> tuple[ChatMessage, ...]:
    """The messages after the system prompt."""
    messages: list[ChatMessage] = []
    index = 0
    while index < len(transcript):
        item = transcript[index]
        index += 1
        if isinstance(item, AssistantStep):
            outcomes: list[ToolOutcome] = []
            while index < len(transcript):
                following = transcript[index]
                if not isinstance(following, ToolOutcome):
                    break
                outcomes.append(following)
                index += 1
            _add_step(messages, item, outcomes, protocol)
        elif isinstance(item, ToolOutcome):
            _add_user(messages, _result_message(item))
        elif isinstance(item, UserTurn):
            _add_user(messages, item.text)
        elif isinstance(item, HarnessNote):
            _add_user(messages, f"{HARNESS_PREFIX} {item.text}")
        else:
            _add_user(messages, f"{HARNESS_PREFIX} Summary of the work so far:\n{item.text}")
    return tuple(messages)


def action_json(thought: str, **fields: JsonValue) -> str:
    """One JSON action the way the `json` protocol writes it: `thought` first.

    Below the top level, object keys are written in sorted order. A store may hand a call's
    arguments back in another key order than the model wrote them (PostgreSQL JSONB does), and
    the same session must still render to the same bytes: the server's prefix cache and the
    message digest both depend on it.
    """
    action: dict[str, JsonValue] = {
        "thought": thought,
        **{name: _key_sorted(value) for name, value in fields.items()},
    }
    return json.dumps(action, ensure_ascii=False, separators=(",", ":"))


def _key_sorted(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {key: _key_sorted(value[key]) for key in sorted(value)}
    if isinstance(value, list):
        return [_key_sorted(item) for item in value]
    return value


def _add_step(
    messages: list[ChatMessage],
    step: AssistantStep,
    outcomes: Sequence[ToolOutcome],
    protocol: Literal["native", "json"],
) -> None:
    by_call = {outcome.call_id: outcome for outcome in outcomes}
    answered = tuple(call for call in step.calls if call.call_id in by_call)
    if protocol == "native":
        if step.text or answered:
            messages.append(ChatMessage(role="assistant", content=step.text, tool_calls=answered))
        messages.extend(
            ChatMessage(
                role="tool", tool_call_id=call.call_id, content=_result_text(by_call[call.call_id])
            )
            for call in answered
        )
    elif answered:
        thought = step.reasoning or step.text
        for call in answered:
            action = action_json(thought, tool=call.name, args=call.args)
            messages.append(ChatMessage(role="assistant", content=action))
            messages.append(
                ChatMessage(role="user", content=_result_message(by_call[call.call_id]))
            )
            thought = ""
    elif step.text:
        action = action_json(step.reasoning, final=step.text)
        messages.append(ChatMessage(role="assistant", content=action))
    asked = {call.call_id for call in step.calls}
    for outcome in outcomes:
        if outcome.call_id not in asked:
            _add_user(messages, _result_message(outcome))


def _add_user(messages: list[ChatMessage], text: str) -> None:
    if messages and messages[-1].role == "user":
        text = f"{messages[-1].content}\n\n{text}"
        messages.pop()
    messages.append(ChatMessage(role="user", content=text))


def _result_message(outcome: ToolOutcome) -> str:
    status = "" if outcome.ok else ", failed"
    body = _ELIDED if outcome.elided else outcome.output
    return f"{TOOL_RESULT_PREFIX} ({outcome.name}{status}):\n{body}"


def _result_text(outcome: ToolOutcome) -> str:
    if outcome.elided:
        return _ELIDED
    return outcome.output if outcome.ok else f"Tool call failed: {outcome.output}"

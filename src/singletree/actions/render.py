"""Turns the transcript into chat messages for either action protocol.

Three rules hold in both protocols, because chat templates of small models break without them:
user-role messages that follow each other are merged into one, a tool call is only shown
together with its result, and a result with no call before it (a harness call, a call cut by
compaction) becomes a user message.

And one for safety: the system prompt tells the model to obey lines that start with the harness's
mark, so no text that came from anywhere else may hold such a line. What the user says after a
tool result or a note is joined to it by the first rule, and is introduced by such a line: else a
tool result could go on with words that pass for the user's.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence

from pydantic import JsonValue

from singletree.events import ActionProtocol
from singletree.protocols import (
    HARNESS_PREFIX,
    TOOL_RESULT_PREFIX,
    USER_SAYS,
    AssistantStep,
    ChatMessage,
    HarnessNote,
    ToolOutcome,
    TranscriptItem,
    UserTurn,
)

# Put before a line that starts with the harness's mark and is not the harness's. The line
# itself stays as it is: it may be a section of a configuration file that the model has to edit.
_QUOTED = "[quoted] "

_BREAKS = "\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"  # what `str.splitlines` ends a line at
# Characters that show nothing or only shape others: Unicode's controls, spaces and format
# characters, variation selectors, fillers and tags.
_UNSEEN = (
    r"\x00-\x09\x0e-\x1b\x1f \x7f-\x84\x86-\xa0\xad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890"
    r"\u0891\u08e2\u115f\u1160\u1680\u17b4\u17b5\u180b-\u180f\u2000-\u200f\u202a-\u202f"
    r"\u205f-\u206f\u2800\u3000\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff9-\ufffb\U000110bd\U000110cd"
    r"\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
)
_COLOUR = r"\x1b\[[0-9;:]*[mK]"  # the escape sequences with which programs colour their output
# The start of a line that opens with something in square brackets, wide forms included. The
# possessive repeats keep the search linear in the length of the text, whatever is in it.
_BRACKETED = re.compile(
    rf"(?:^|(?<=[{_BREAKS}]))(?:{_COLOUR}|[{_UNSEEN}])*+"
    rf"([\[\uff3b\ufe47][^\]\uff3d\ufe48{_BREAKS}]*+[\]\uff3d\ufe48])"
)
_NOT_SHOWN = re.compile(rf"{_COLOUR}|[{_UNSEEN}]")


def render_messages(
    transcript: Sequence[TranscriptItem], protocol: ActionProtocol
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
            joined = bool(messages) and messages[-1].role == "user"
            introduced = joined and not isinstance(transcript[index - 2], UserTurn)
            _add_user(messages, f"{USER_SAYS}\n{item.text}" if introduced else item.text)
        elif isinstance(item, HarnessNote):
            # A note can quote what a command printed, and a summary what a file said.
            _add_user(messages, f"{HARNESS_PREFIX} {quoted(item.text)}")
        else:
            summary = quoted(item.text)
            _add_user(messages, f"{HARNESS_PREFIX} Summary of the work so far:\n{summary}")
    return tuple(messages)


def quoted(text: str) -> str:
    """The text with every line that a reader could take for the harness's marked as a quote.

    A line counts when it starts with the harness's mark in any letter case and any width,
    after or around characters that do not show. A line that has the mark further on, as a
    numbered line of a file or a search hit has, does not start with it and is left alone."""
    return _BRACKETED.sub(
        lambda line: f"{_QUOTED}{line[0]}" if _is_mark(line[1]) else line[0], text
    )


def _is_mark(bracketed: str) -> bool:
    shown = _NOT_SHOWN.sub("", unicodedata.normalize("NFKC", bracketed))
    return shown.casefold() == HARNESS_PREFIX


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
    protocol: ActionProtocol,
) -> None:
    by_call = {outcome.call_id: outcome for outcome in outcomes}
    answered = tuple(call for call in step.calls if call.call_id in by_call)
    if protocol == "native":
        if step.text or answered:
            text = quoted(step.text)  # the model can repeat what it read
            messages.append(ChatMessage(role="assistant", content=text, tool_calls=answered))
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
    return quoted(f"{TOOL_RESULT_PREFIX} ({outcome.name}{status}):\n{outcome.output}")


def _result_text(outcome: ToolOutcome) -> str:
    return quoted(outcome.output if outcome.ok else f"Tool call failed: {outcome.output}")

"""The context budget: when the transcript must shrink and what it gives up first.

Compaction starts late (75% of the budget) and cuts deep (to 50%), so it is rare and the
server's prefix cache survives between compactions.
"""

from __future__ import annotations

from collections.abc import Sequence

from singletree.config import EndpointConfig
from singletree.events import SessionConfig
from singletree.protocols import (
    AssistantStep,
    Capabilities,
    ChatMessage,
    HarnessNote,
    ModelRequest,
    Summary,
    ToolOutcome,
    TranscriptItem,
    UserTurn,
)
from singletree.state import Entry, canonical, elision_stub

COMPACT_ABOVE = 0.75  # of the budget: compaction starts here
COMPACT_TARGET = 0.5  # of the budget: eliding that leaves more than this is followed by a summary
KEEP_RECENT = 4  # tool outputs that are never elided, and assistant steps never summarised
SUMMARY_MAX_TOKENS = 400

_RESERVED_TOKENS = 64  # room for what the chat template adds around the messages
_ITEM_CHARS = 600  # how much of one step the summariser is shown
_CUT_MARK = " [...] "

_SUMMARY_INSTRUCTIONS = (
    "You compress the work history of a coding agent so that it can go on with less context. "
    "Summarise the history below as facts: what was done, what was found, what changed in the "
    "workspace, and what is still open. Keep file paths, names, commands, values and error "
    "messages exact. Do not give advice and do not address anyone. Use at most 200 words."
)


def token_budget(capabilities: Capabilities, endpoint: EndpointConfig) -> int:
    """Prompt tokens one request may use and still leave room for the answer."""
    return capabilities.context_window - endpoint.max_output_tokens - _RESERVED_TOKENS


def elidable(transcript: Sequence[TranscriptItem], keep: int = KEEP_RECENT) -> tuple[str, ...]:
    """Call ids of the tool outputs to replace with a stub: all but the `keep` most recent,
    skipping those already elided and those no longer than the stub."""
    outcomes = [item for item in transcript if isinstance(item, ToolOutcome)]
    return tuple(
        outcome.call_id
        for outcome in outcomes[:-keep]
        if not outcome.elided and len(outcome.output) > len(elision_stub(outcome.output))
    )


def summary_cut(entries: Sequence[Entry]) -> int | None:
    """The log position up to which the transcript can be summarised, keeping the most recent
    assistant steps and their results whole. None when there is nothing older than those."""
    steps = [i for i, entry in enumerate(entries) if isinstance(entry.item, AssistantStep)]
    if len(steps) <= KEEP_RECENT:
        return None
    return entries[steps[-KEEP_RECENT] - 1].seq


def summary_request(
    entries: Sequence[Entry],
    upto_seq: int,
    *,
    model: str,
    config: SessionConfig,
    slot_id: int | None,
    max_tokens: int,
    max_chars: int,
) -> ModelRequest:
    """A plain request (no tools) that asks for a summary of the entries up to `upto_seq`.
    The history is cut to `max_chars` so the request itself fits the context window."""
    lines = [_line(entry.item) for entry in entries if entry.seq <= upto_seq]
    return ModelRequest(
        model=model,
        messages=(
            ChatMessage(role="system", content=_SUMMARY_INSTRUCTIONS),
            ChatMessage(role="user", content=_clip("\n".join(lines), max_chars)),
        ),
        temperature=config.temperature,
        seed=config.seed,
        max_tokens=max_tokens,
        slot_id=slot_id,
    )


def _line(item: TranscriptItem) -> str:
    match item:
        case UserTurn():
            text = f"User: {item.text}"
        case AssistantStep():
            calls = [f"called {call.name}({canonical(call.args)})" for call in item.calls]
            text = "Agent: " + "; ".join(part for part in (item.text, *calls) if part)
        case ToolOutcome():
            text = f"Result of {item.name} ({'ok' if item.ok else 'failed'}): {item.output}"
        case HarnessNote():
            text = f"Harness: {item.text}"
        case Summary():
            return _entry(f"Earlier summary: {item.text}")  # short, and all that is left of it
    return _entry(_clip(text, _ITEM_CHARS))


def _entry(text: str) -> str:
    """One entry of the history. Its further lines are set in, so that no line of a tool's
    output can pass for an entry of its own, such as something the user said."""
    return "\n  ".join(text.splitlines())


def _clip(text: str, limit: int) -> str:
    """The head and tail of a text that is over the limit."""
    if len(text) <= limit:
        return text
    half = max(limit - len(_CUT_MARK), 0) // 2
    return f"{text[:half]}{_CUT_MARK}{text[len(text) - half :]}"

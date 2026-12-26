"""A deterministic stand-in for a model server, for demos, end-to-end tests and load tests.

It decides from the conversation alone, so it needs no state and any worker can resume a
session that uses it. It follows the directive in the last message the user wrote:

- `!tool <name> <json>`: call that tool once, then answer with the first line of its result;
- `!say <text>`: say the text;
- no directive: quote a tool result if one is the latest message, else give a canned answer.

A call the harness made on its own (the workspace listing before the first step) is not
mistaken for the directive's call, unless the directive asks for that same tool. A message that
reaches the model joined to a tool result (one sent while the tool ran) is told from the result
by the line that introduces it, and is followed when it starts with a directive.

The arguments of `!tool` are passed on as written, valid JSON or not, which makes it a way to
exercise repair end to end. A model id ending in `:<N>tps` paces the output at N tokens a second.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from singletree.config import EndpointConfig
from singletree.events import Usage
from singletree.protocols import (
    HARNESS_PREFIX,
    TOOL_RESULT_PREFIX,
    USER_SAYS,
    Capabilities,
    ChatMessage,
    DeltaSink,
    ModelRequest,
    ModelResult,
    RawToolCall,
)

CANNED_ANSWER = (
    "This is the scripted model. Send `!tool <name> <json>` to make it call a tool, "
    "or `!say <text>` to make it say something."
)
_THOUGHT = "Following the script."
_RATE = re.compile(r":(\d+)tps$")
_TOOL = re.compile(r"^!tool[ \t]+(\S+)[ \t]*(.*)$", re.MULTILINE)
_SAY = re.compile(r"^!say[ \t]+(.*)$", re.MULTILINE)
_DIRECTIVE = re.compile(r"!(tool|say)[ \t]")
_USER_SAYS = re.compile(rf"^{re.escape(USER_SAYS)}\n", re.MULTILINE)
_PIECE = re.compile(r"\s*\S+\s*")
_CHARS_PER_TOKEN = 4


@dataclass(frozen=True, slots=True)
class _ToolUse:
    name: str
    arguments: str


class ScriptedClient:
    def __init__(
        self,
        endpoint: EndpointConfig,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        rate = _RATE.search(endpoint.model)
        self._seconds_per_token = 1 / int(rate[1]) if rate and int(rate[1]) > 0 else 0.0
        self._sleep = sleep
        self._capabilities = Capabilities(
            context_window=endpoint.context_window or Capabilities().context_window,
            json_schema=True,
            slots=endpoint.slots,
        )

    async def capabilities(self) -> Capabilities:
        return self._capabilities

    async def check(self) -> None:
        return None

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        reply = _decide(request.messages)
        text = ""
        tool_calls: tuple[RawToolCall, ...] = ()
        if isinstance(reply, str):
            text = reply
            if request.response_schema is not None:
                text = json.dumps({"thought": _THOUGHT, "final": reply}, ensure_ascii=False)
        elif request.response_schema is not None:
            head = json.dumps({"thought": _THOUGHT, "tool": reply.name}, ensure_ascii=False)
            text = f'{head[:-1]}, "args": {reply.arguments}}}'
        elif request.tools:
            tool_calls = (
                RawToolCall(call_id="call_0", name=reply.name, arguments=reply.arguments),
            )
        else:
            text = CANNED_ANSWER
        pieces = _PIECE.findall(text or "".join(call.arguments for call in tool_calls))
        for piece in pieces:
            if self._seconds_per_token:
                await self._sleep(self._seconds_per_token)
            if text and on_delta is not None:
                await on_delta("text", piece)
        prompt_chars = sum(len(message.content) for message in request.messages)
        return ModelResult(
            text=text,
            tool_calls=tool_calls,
            finish_reason="tool_calls" if tool_calls else "stop",
            usage=Usage(
                prompt_tokens=prompt_chars // _CHARS_PER_TOKEN, completion_tokens=len(pieces)
            ),
            ttft_ms=self._seconds_per_token * 1000 if pieces else None,
            total_ms=self._seconds_per_token * 1000 * len(pieces),
        )

    async def close(self) -> None:
        return None


def _decide(messages: Sequence[ChatMessage]) -> str | _ToolUse:
    """The text to say, or the tool to call."""
    written = [_by_user(message) for message in messages]
    said_at = max((index for index, text in enumerate(written) if text is not None), default=-1)
    said = written[said_at] or "" if said_at >= 0 else ""
    after = messages[said_at + 1 :]
    tool, say = _TOOL.search(said), _SAY.search(said)
    if tool is not None and (say is None or tool.start() < say.start()):
        use = _ToolUse(name=tool[1], arguments=tool[2].strip() or "{}")
        made = next(
            (
                index
                for index, message in enumerate(after)
                if message.role == "assistant" and _called(message) in (None, use.name)
            ),
            None,
        )
        return use if made is None else _report(after[made + 1 :])
    if say is not None:
        return say[1]
    return _report(after[-1:]) if after and _tool_result(after[-1]) is not None else CANNED_ANSWER


def _by_user(message: ChatMessage) -> str | None:
    """What a person wrote in this message, or None when it is all tool result or harness note.

    The renderer joins user-role messages that follow each other. So a message the user sent
    while a tool ran arrives at the end of that result, after the line that introduces it. More
    than one can come there, each a paragraph.
    """
    if message.role != "user":
        return None
    if _tool_result(message) is None and not message.content.startswith(HARNESS_PREFIX):
        return message.content
    _, *said = _USER_SAYS.split(message.content)
    paragraphs = said[-1].split("\n\n") if said else []
    return next((part for part in reversed(paragraphs) if _DIRECTIVE.match(part)), None)


def _called(message: ChatMessage) -> str | None:
    """The tool an assistant message calls, in either protocol, when that can be told."""
    if message.tool_calls:
        return message.tool_calls[0].name
    try:
        action = json.loads(message.content)
    except ValueError:
        return None
    name = action.get("tool") if isinstance(action, dict) else None
    return name if isinstance(name, str) else None


def _report(messages: Sequence[ChatMessage]) -> str:
    result = next((r for m in messages if (r := _tool_result(m)) is not None), "")
    lines = result.strip().splitlines()
    return f"Done. The tool returned: {lines[0] if lines else '(nothing)'}"


def _tool_result(message: ChatMessage) -> str | None:
    """The output a message carries when it is a tool result in either action protocol."""
    if message.role == "tool":
        return message.content
    if message.role == "user" and message.content.startswith(TOOL_RESULT_PREFIX):
        return message.content.partition("\n")[2]
    return None

"""A deterministic stand-in for a model server, for demos, end-to-end tests and load tests.

It decides from the conversation alone, so it needs no state and any worker can resume a
session that uses it:

- right after a tool result it answers with the first line of that result;
- otherwise it follows a directive in the last user message, `!tool <name> <json>` or
  `!say <text>`;
- otherwise it gives a canned answer.

The arguments of `!tool` are passed on as written, valid JSON or not, which makes it a way to
exercise repair end to end. A model id ending in `:<N>tps` paces the output at N tokens a second.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from singletree.actions.render import TOOL_RESULT_PREFIX
from singletree.config import EndpointConfig
from singletree.events import Usage
from singletree.protocols import (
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
        self._capabilities = Capabilities(json_schema=True, slots=endpoint.slots)
        if endpoint.context_window is not None:
            self._capabilities = self._capabilities.model_copy(
                update={"context_window": endpoint.context_window}
            )

    async def capabilities(self) -> Capabilities:
        return self._capabilities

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
    last_assistant = max(
        (index for index, message in enumerate(messages) if message.role == "assistant"),
        default=-1,
    )
    tail = messages[last_assistant + 1 :]
    if last_assistant >= 0 and tail:
        result = _tool_result(tail[0])
        if result is not None:
            lines = result.strip().splitlines()
            return f"Done. The tool returned: {lines[0] if lines else '(nothing)'}"
    for message in reversed(tail):
        if message.role != "user":
            continue
        tool, say = _TOOL.search(message.content), _SAY.search(message.content)
        if tool is not None and (say is None or tool.start() < say.start()):
            return _ToolUse(name=tool[1], arguments=tool[2].strip() or "{}")
        return say[1] if say is not None else CANNED_ANSWER
    return CANNED_ANSWER


def _tool_result(message: ChatMessage) -> str | None:
    """The output a message carries when it is a tool result in either action protocol."""
    if message.role == "tool":
        return message.content
    if message.role == "user" and message.content.startswith(TOOL_RESULT_PREFIX):
        return message.content.partition("\n")[2]
    return None

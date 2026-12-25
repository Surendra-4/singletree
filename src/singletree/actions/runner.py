"""The step runner: builds each model request and reads each reply."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Sequence
from typing import Literal

from pydantic import JsonValue

from singletree.actions.parse import ReplyReader
from singletree.actions.prompt import system_text
from singletree.actions.render import render_messages
from singletree.actions.schema import action_schema
from singletree.actions.stream import ActionStream
from singletree.config import EndpointConfig
from singletree.events import Protocol_, SessionConfig
from singletree.protocols import (
    Capabilities,
    ChatMessage,
    DeltaSink,
    ExistenceCheck,
    ModelClient,
    ModelRequest,
    PreparedStep,
    RefTable,
    Step,
    ToolSpec,
    TranscriptItem,
)


class DefaultStepRunner:
    def prepare(
        self,
        *,
        endpoint: EndpointConfig,
        capabilities: Capabilities,
        config: SessionConfig,
        transcript: Sequence[TranscriptItem],
        tools: Sequence[ToolSpec],
        refs: RefTable,
        chars_per_token: float,
    ) -> PreparedStep:
        protocol = choose_protocol(config.features.protocol, capabilities)
        enforced = protocol == "json" and capabilities.json_schema
        system = system_text(config.system_prompt, protocol, tools, enforced=enforced)
        history = render_messages(transcript, protocol)
        schema: dict[str, JsonValue] | None = None
        grounded = 0
        if enforced:
            constrain = config.features.grounding == "constrain"
            schema, grounded = action_schema(tools, refs if constrain else {})
        request = ModelRequest(
            model=endpoint.model,
            messages=(ChatMessage(role="system", content=system), *history),
            tools=tuple(tools) if protocol == "native" else (),
            response_schema=schema,
            temperature=config.temperature,
            seed=config.seed,
            max_tokens=endpoint.max_output_tokens,
        )
        return PreparedStep(
            request=request,
            protocol=protocol,
            enforced=enforced,
            system_digest=_digest(system),
            tools_digest=_digest([spec.model_dump(mode="json") for spec in tools]),
            messages_digest=_digest([message.model_dump(mode="json") for message in history]),
            est_prompt_tokens=math.ceil(_prompt_chars(request) / chars_per_token),
            grounded_params=grounded,
        )

    async def execute(
        self,
        prepared: PreparedStep,
        client: ModelClient,
        *,
        config: SessionConfig,
        tools: Sequence[ToolSpec],
        refs: RefTable,
        slot_id: int | None,
        new_call_id: Callable[[], str],
        on_delta: DeltaSink | None = None,
        exists: ExistenceCheck | None = None,
    ) -> Step:
        request = prepared.request.model_copy(update={"slot_id": slot_id})
        reader = ReplyReader(tools, refs, config.features, new_call_id, exists)
        if prepared.protocol == "native":
            return await reader.read_native(await client.complete(request, on_delta=on_delta))
        sink = None if on_delta is None else _action_sink(on_delta)
        return await reader.read_json(await client.complete(request, on_delta=sink))


def choose_protocol(wanted: Protocol_, capabilities: Capabilities) -> Literal["native", "json"]:
    """`auto` takes the JSON action where the server enforces its schema, else native tool
    calls, and the JSON action again for a server that has no tool calls at all."""
    if wanted != "auto":
        return wanted
    return "json" if capabilities.json_schema or not capabilities.native_tools else "native"


def _action_sink(on_delta: DeltaSink) -> DeltaSink:
    """A sink that shows a JSON action as it streams: `thought` as reasoning, `final` as text."""
    stream = ActionStream()

    async def sink(kind: Literal["text", "reasoning"], piece: str) -> None:
        if kind == "reasoning":
            await on_delta(kind, piece)
            return
        for field_kind, content in stream.feed(piece):
            await on_delta(field_kind, content)

    return sink


def _digest(value: JsonValue) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _prompt_chars(request: ModelRequest) -> int:
    """Characters the server will turn into prompt tokens: messages, their tool calls and, in
    the native protocol, the tool declarations its chat template writes out."""
    chars = 0
    for message in request.messages:
        chars += len(message.content)
        for call in message.tool_calls:
            chars += len(call.name) + len(json.dumps(call.args, ensure_ascii=False))
    for spec in request.tools:
        chars += len(spec.name) + len(spec.description)
        chars += len(json.dumps(spec.parameters, ensure_ascii=False))
    return chars

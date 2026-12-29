"""The step runner: builds each model request and reads each reply."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Sequence

from pydantic import JsonValue

from singletree.actions.parse import ReplyReader
from singletree.actions.prompt import system_text
from singletree.actions.render import render_messages
from singletree.actions.schema import MAX_FORCED_ANSWER_CHARS, action_schema
from singletree.actions.stream import ActionStream
from singletree.config import EndpointConfig
from singletree.events import ActionProtocol, Protocol_, SessionConfig
from singletree.protocols import (
    DELEGATE_TOOL,
    Capabilities,
    ChatMessage,
    DeltaKind,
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
        final_only: bool = False,
        delegated: bool = False,
    ) -> PreparedStep:
        protocol = choose_protocol(config.features.protocol, capabilities)
        enforced = protocol == "json" and capabilities.json_schema
        usable = () if final_only else tuple(tools)
        # A step that may only answer comes after many steps that had the tools, and the
        # server has their prompt cached. Where the schema is enforced, the schema alone keeps
        # the model from calling a tool, so the prompt goes on describing them and the cache
        # holds. Where nothing enforces the shape, the tools have to leave the prompt too.
        described = tools if enforced else usable
        system = system_text(config.system_prompt, protocol, described, enforced=enforced)
        history = render_messages(transcript, protocol)
        schema: dict[str, JsonValue] | None = None
        grounded = 0
        if enforced:
            constrain = config.features.grounding == "constrain"
            allowed = [s for s in usable if not (delegated and s.name == DELEGATE_TOOL)]
            schema, grounded = action_schema(
                allowed, refs if constrain else {}, final_only=final_only
            )
        request = ModelRequest(
            model=endpoint.model,
            messages=(ChatMessage(role="system", content=system), *history),
            tools=usable if protocol == "native" else (),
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
            tools_digest=tools_digest(usable),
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
        final_only: bool = False,
    ) -> Step:
        request = prepared.request.model_copy(update={"slot_id": slot_id})
        usable = () if final_only else tools
        reader = ReplyReader(usable, refs, config.features, new_call_id, exists)
        if prepared.protocol == "native":
            return await reader.read_native(await client.complete(request, on_delta=on_delta))
        sink = None if on_delta is None else _action_sink(on_delta)
        step = await reader.read_json(await client.complete(request, on_delta=sink))
        # Only this answer has a bound, counted by the grammar in code points of the decoded
        # `final` (an escape is one), so one that fills it was cut there. The grammar can also
        # end an answer a few short, when the next token would not fit (once in seven): "stop".
        if (
            final_only
            and prepared.enforced
            and not step.calls
            and step.parse_error is None
            and len(step.text) == MAX_FORCED_ANSWER_CHARS
        ):
            return step.model_copy(update={"finish_reason": "length"})
        return step


def tools_digest(tools: Sequence[ToolSpec]) -> str:
    """What `model.requested` records of the tools a request offered."""
    return _digest([spec.model_dump(mode="json") for spec in tools])


def choose_protocol(wanted: Protocol_, capabilities: Capabilities) -> ActionProtocol:
    """`auto` takes the JSON action where the server enforces its schema, else native tool
    calls."""
    if wanted != "auto":
        return wanted
    return "json" if capabilities.json_schema else "native"


def _action_sink(on_delta: DeltaSink) -> DeltaSink:
    """A sink that shows a JSON action as it streams: `thought` as reasoning, `final` as text."""
    stream = ActionStream()

    async def sink(kind: DeltaKind, piece: str) -> None:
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

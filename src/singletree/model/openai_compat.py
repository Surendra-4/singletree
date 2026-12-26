"""A streaming client for OpenAI-compatible chat servers, with what llama.cpp offers on top.

llama.cpp is detected by its `/props` endpoint. For it the client pins requests to a slot,
keeps the prompt cache on, reads exact token counts from `timings` and switches thinking off
where the chat template has a switch: a small model that thinks first spends the whole output
budget before the action, and the `json` protocol already asks for a `thought`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from singletree.config import EndpointConfig
from singletree.events import FinishReason, Usage
from singletree.protocols import (
    Capabilities,
    ChatMessage,
    DeltaSink,
    ModelError,
    ModelRequest,
    ModelResult,
    RawToolCall,
    ToolSpec,
)

logger = logging.getLogger(__name__)

_CONNECT_TIMEOUT_S = 10.0
_PROBE_TIMEOUT_S = 10.0
_DEFAULT_WINDOW = Capabilities().context_window  # when neither endpoint nor server names one
_ERROR_BODY_CHARS = 500
_SCHEMA_ERROR = "JSON schema error"  # llama.cpp answers 500 to a schema it cannot compile


class _Wire(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class _FunctionDelta(_Wire):
    name: str | None = None
    arguments: str | None = None


class _ToolCallDelta(_Wire):
    index: int | None = None
    id: str | None = None
    function: _FunctionDelta = _FunctionDelta()


class _MessageDelta(_Wire):
    content: str | None = None
    reasoning_content: str | None = None
    tool_calls: tuple[_ToolCallDelta, ...] | None = None


class _Choice(_Wire):
    delta: _MessageDelta = _MessageDelta()
    finish_reason: str | None = None


class _PromptDetails(_Wire):
    cached_tokens: int = 0


class _WireUsage(_Wire):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_tokens_details: _PromptDetails | None = None


class _Timings(_Wire):
    cache_n: int = 0
    prompt_n: int = 0
    predicted_n: int = 0


class _WireError(_Wire):
    message: str = ""
    type: str = ""


class _Chunk(_Wire):
    choices: tuple[_Choice, ...] = ()
    usage: _WireUsage | None = None
    timings: _Timings | None = None
    error: _WireError | str | None = None


class _ErrorBody(_Wire):
    error: _WireError | str | None = None


class _GenerationSettings(_Wire):
    n_ctx: int | None = None


class _Props(_Wire):
    default_generation_settings: _GenerationSettings | None = None
    total_slots: int | None = None
    chat_template: str = ""


@dataclass(frozen=True, slots=True)
class _Probe:
    capabilities: Capabilities
    thinking_switch: bool  # the chat template reads `enable_thinking`


class _ToolCalls:
    """Tool calls assembled from stream deltas, kept in the order the server opened them."""

    def __init__(self) -> None:
        self._ids: dict[int, str] = {}
        self._names: dict[int, str] = {}
        self._arguments: dict[int, str] = {}

    def add(self, delta: _ToolCallDelta) -> None:
        key = self._key(delta)
        if delta.id:
            self._ids[key] = delta.id
        self._names[key] = self._names.get(key, "") + (delta.function.name or "")
        self._arguments[key] = self._arguments.get(key, "") + (delta.function.arguments or "")

    def _key(self, delta: _ToolCallDelta) -> int:
        """The server's index, or for servers that send none: a new call per id."""
        if delta.index is not None:
            return delta.index
        if delta.id is not None or not self._names:
            return len(self._names)
        return len(self._names) - 1

    def finished(self) -> tuple[RawToolCall, ...]:
        return tuple(
            RawToolCall(
                call_id=self._ids.get(key, f"call_{position}"),
                name=name,
                arguments=self._arguments[key],
            )
            for position, (key, name) in enumerate(self._names.items())
        )


class OpenAICompatClient:
    def __init__(
        self,
        endpoint: EndpointConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        headers: dict[str, str] = {}
        if endpoint.api_key_env is not None:
            key = os.environ.get(endpoint.api_key_env)
            if not key:
                raise ModelError(
                    "config",
                    f"endpoint {endpoint.name}: environment variable "
                    f"{endpoint.api_key_env} is not set",
                    retryable=False,
                )
            headers["Authorization"] = f"Bearer {key}"
        base = endpoint.base_url.rstrip("/")
        self._endpoint = endpoint
        self._server = f"The model server {endpoint.name}"  # how a fault names it
        self._chat_url = f"{base}/chat/completions"
        self._props_url = f"{base.removesuffix('/v1')}/props"
        self._models_url = f"{base}/models"
        self._http = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(endpoint.request_timeout_s, connect=_CONNECT_TIMEOUT_S),
            transport=transport,
        )
        self._monotonic = monotonic
        self._heard_at = float("-inf")  # when the server last gave any call a part of its answer
        self._probe_lock = asyncio.Lock()
        self._probe: _Probe | None = None

    async def capabilities(self) -> Capabilities:
        return (await self._probed()).capabilities

    async def check(self) -> None:
        """Any answer that is not a server error will do: a key may be allowed to run the model
        and not to list the models. llama.cpp is asked for `/props`, which it refuses while it
        is still loading a model; its list of models it gives even then."""
        probe = await self._probed()
        llamacpp = probe.capabilities.backend == "llamacpp"
        await self._get(self._props_url if llamacpp else self._models_url)

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        body = _request_body(request, await self._probed())
        text: list[str] = []
        reasoning: list[str] = []
        calls = _ToolCalls()
        finish: str | None = None
        usage: _WireUsage | None = None
        timings: _Timings | None = None
        first_piece_at: float | None = None
        started = self._monotonic()
        limit_s = self._endpoint.first_token_limit_s
        clock = asyncio.get_running_loop().time  # the one that asyncio.timeout goes by
        began = clock()
        try:
            async with (
                asyncio.timeout(limit_s) as deadline,
                self._http.stream("POST", self._chat_url, json=body) as response,
            ):
                if response.status_code != httpx.codes.OK:
                    raise self._http_error(response.status_code, await response.aread())
                async for chunk in _chunks(response):
                    if chunk.error is not None:
                        raise ModelError(
                            "server_error",
                            f"{self._server} failed mid-stream: {_error_text(chunk.error)}",
                            retryable=True,
                        )
                    usage = chunk.usage or usage
                    timings = chunk.timings or timings
                    for choice in chunk.choices[:1]:
                        delta = choice.delta
                        finish = choice.finish_reason or finish
                        piece = delta.content or delta.reasoning_content or delta.tool_calls
                        if piece or choice.finish_reason:
                            self._heard_at = clock()
                        if first_piece_at is None and piece:
                            first_piece_at = self._monotonic()
                            limit_s = self._endpoint.request_timeout_s
                            deadline.reschedule(began + limit_s)
                        if delta.reasoning_content:
                            reasoning.append(delta.reasoning_content)
                            if on_delta is not None:
                                await on_delta("reasoning", delta.reasoning_content)
                        if delta.content:
                            text.append(delta.content)
                            if on_delta is not None:
                                await on_delta("text", delta.content)
                        for call in delta.tool_calls or ():
                            calls.add(call)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelError(
                "timeout",
                f"{self._server} did not answer within {limit_s:g} s",
                retryable=True,
                hung=self._heard_at <= began,
            ) from exc
        except httpx.TransportError as exc:
            raise self._unreachable(exc) from exc
        if finish is None:
            raise ModelError(
                "bad_response",
                f"{self._server} closed the stream before the model finished",
                retryable=True,
            )
        tool_calls = calls.finished()
        return ModelResult(
            text="".join(text),
            reasoning="".join(reasoning),
            tool_calls=tool_calls,
            finish_reason=_finish_reason(finish, has_calls=bool(tool_calls)),
            usage=_usage(usage, timings),
            ttft_ms=None if first_piece_at is None else (first_piece_at - started) * 1000,
            total_ms=(self._monotonic() - started) * 1000,
        )

    async def close(self) -> None:
        await self._http.aclose()

    async def _probed(self) -> _Probe:
        """Probe on first use. A server that cannot be reached raises and is asked again."""
        async with self._probe_lock:
            if self._probe is None:
                self._probe = await self._run_probe()
                found = self._probe.capabilities
                logger.info(
                    "probed model endpoint",
                    extra={
                        "endpoint": self._endpoint.name,
                        "backend": found.backend,
                        "context_window": found.context_window,
                        "slots": found.slots,
                    },
                )
            return self._probe

    async def _run_probe(self) -> _Probe:
        endpoint = self._endpoint
        props = await self._llamacpp_props() if endpoint.backend in ("auto", "llamacpp") else None
        if props is None:
            if endpoint.backend == "llamacpp":
                # Going on would mean guessing the context window and the slot count.
                raise ModelError(
                    "bad_response",
                    f"{self._server} is configured as llama.cpp but its /props cannot be read",
                    retryable=True,
                )
            if endpoint.backend == "auto":
                logger.warning(
                    "no readable /props: treating the endpoint as a generic "
                    "OpenAI-compatible server",
                    extra={"endpoint": endpoint.name},
                )
            generic = Capabilities(
                backend=_generic_backend(endpoint.backend),
                context_window=endpoint.context_window or _DEFAULT_WINDOW,
                slots=endpoint.slots,
            )
            return _Probe(generic, thinking_switch=False)
        settings = props.default_generation_settings or _GenerationSettings()
        llamacpp = Capabilities(
            backend="llamacpp",
            context_window=endpoint.context_window or settings.n_ctx or _DEFAULT_WINDOW,
            json_schema=True,
            slots=endpoint.slots or props.total_slots,
            slot_pinning=True,
        )
        return _Probe(llamacpp, thinking_switch="enable_thinking" in props.chat_template)

    async def _llamacpp_props(self) -> _Props | None:
        """What `/props` says, or None when it does not answer as llama.cpp does."""
        response = await self._get(self._props_url)
        if response.status_code != httpx.codes.OK:
            return None
        try:
            props = _Props.model_validate_json(response.content)
        except ValidationError:
            return None
        return props if props.default_generation_settings is not None else None

    async def _get(self, url: str) -> httpx.Response:
        """The answer to a question that costs the server nothing. A server that is down, slow
        or answers with a server error raises ModelError."""
        try:
            response = await self._http.get(url, timeout=_PROBE_TIMEOUT_S)
        except httpx.TimeoutException as exc:
            raise ModelError(
                "timeout", f"{self._server} did not answer the probe", retryable=True
            ) from exc
        except httpx.TransportError as exc:
            raise self._unreachable(exc) from exc
        if response.status_code >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise self._http_error(response.status_code, response.content)
        return response

    def _unreachable(self, exc: httpx.TransportError) -> ModelError:
        reason = str(exc) or type(exc).__name__  # a connection cut while it is read says nothing
        return ModelError("connection", f"{self._server} is unreachable: {reason}", retryable=True)

    def _http_error(self, status: int, body: bytes) -> ModelError:
        try:
            error = _ErrorBody.model_validate_json(body).error
        except ValidationError:
            error = None
        detail = (_error_text(error) if error is not None else "") or body.decode(errors="replace")
        message = f"{self._server} answered HTTP {status}: {detail[:_ERROR_BODY_CHARS]}"
        if isinstance(error, _WireError) and error.type == "exceed_context_size_error":
            return ModelError("context_overflow", message, retryable=False)
        if status == httpx.codes.TOO_MANY_REQUESTS:
            return ModelError("rate_limited", message, retryable=True)
        if status >= httpx.codes.INTERNAL_SERVER_ERROR and not detail.startswith(_SCHEMA_ERROR):
            return ModelError("server_error", message, retryable=True)
        return ModelError("bad_request", message, retryable=False)


def _generic_backend(
    backend: Literal["auto", "llamacpp", "ollama", "vllm", "openai", "scripted"],
) -> Literal["ollama", "vllm", "openai", "unknown"]:
    match backend:
        case "ollama" | "vllm" | "openai":
            return backend
        case _:
            return "unknown"


async def _chunks(response: httpx.Response) -> AsyncIterator[_Chunk]:
    """The `data:` events of a server-sent event stream, up to `[DONE]`."""
    async for line in response.aiter_lines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            return
        try:
            yield _Chunk.model_validate_json(data)
        except ValidationError as exc:
            raise ModelError(
                "bad_response", f"unreadable stream event: {data[:200]}", retryable=True
            ) from exc


def _error_text(error: _WireError | str) -> str:
    return error if isinstance(error, str) else error.message


def _finish_reason(finish: str, *, has_calls: bool) -> FinishReason:
    if finish == "length":
        return "length"
    return "tool_calls" if has_calls else "stop"


def _usage(usage: _WireUsage | None, timings: _Timings | None) -> Usage:
    """llama.cpp `timings` are exact per request, so they win over `usage`."""
    if timings is not None:
        return Usage(
            prompt_tokens=timings.cache_n + timings.prompt_n,
            completion_tokens=timings.predicted_n,
            cached_tokens=timings.cache_n,
        )
    if usage is not None:
        details = usage.prompt_tokens_details
        return Usage(
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            cached_tokens=details.cached_tokens if details is not None else 0,
        )
    return Usage()


def _request_body(request: ModelRequest, probe: _Probe) -> dict[str, JsonValue]:
    body: dict[str, JsonValue] = {
        "model": request.model,
        "messages": [_wire_message(message) for message in request.messages],
        "stream": True,
        "stream_options": {"include_usage": True},
        "temperature": request.temperature,
        "max_tokens": request.max_tokens,
    }
    if request.seed is not None:
        body["seed"] = request.seed
    if request.tools:
        body["tools"] = [_wire_tool(spec) for spec in request.tools]
    if request.response_schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "action", "strict": True, "schema": request.response_schema},
        }
    if probe.capabilities.backend == "llamacpp":
        body["cache_prompt"] = True
        if request.slot_id is not None:
            body["id_slot"] = request.slot_id
        if probe.thinking_switch:
            body["chat_template_kwargs"] = {"enable_thinking": False}
    return body


def _wire_message(message: ChatMessage) -> dict[str, JsonValue]:
    wire: dict[str, JsonValue] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        wire["tool_calls"] = [
            {
                "id": call.call_id,
                "type": "function",
                "function": {
                    "name": call.name,
                    # Sorted keys: a store may return the arguments in another key order
                    # (PostgreSQL JSONB does), and the prompt must not change with it.
                    "arguments": json.dumps(call.args, ensure_ascii=False, sort_keys=True),
                },
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        wire["tool_call_id"] = message.tool_call_id
    return wire


def _wire_tool(spec: ToolSpec) -> dict[str, JsonValue]:
    return {
        "type": "function",
        "function": {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        },
    }

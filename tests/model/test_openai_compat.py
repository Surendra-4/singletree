"""The OpenAI-compatible client against a mocked server: streaming, probing, errors, cancelling."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from pydantic import JsonValue

from singletree.config import EndpointConfig
from singletree.events import ToolCall, Usage
from singletree.model.openai_compat import OpenAICompatClient
from singletree.protocols import ChatMessage, ModelError, ModelRequest, RawToolCall, ToolSpec

ENDPOINT = EndpointConfig(name="local", base_url="http://model.test/v1", model="tiny")
REQUEST = ModelRequest(model="tiny", messages=(ChatMessage(role="user", content="hi"),))
LLAMACPP_PROPS: dict[str, JsonValue] = {
    "default_generation_settings": {"n_ctx": 8192, "params": {}},
    "total_slots": 2,
    "chat_template": "{% if enable_thinking %}<think>{% endif %}",
}

Event = dict[str, JsonValue] | str


def chunk(
    delta: dict[str, JsonValue] | None = None, finish: str | None = None, **top: JsonValue
) -> dict[str, JsonValue]:
    return {"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}], **top}


def sse(*events: Event) -> httpx.Response:
    lines = [event if isinstance(event, str) else json.dumps(event) for event in events]
    return httpx.Response(200, content="".join(f"data: {line}\n\n" for line in lines).encode())


TEXT_STREAM = (chunk({"content": "ok"}), chunk(finish="stop"), "[DONE]")


class FakeServer:
    """Answers `/props` and `/v1/chat/completions`, and keeps what it was asked."""

    def __init__(
        self,
        completion: httpx.Response | Callable[[], httpx.Response],
        props: dict[str, JsonValue] | int = 404,
    ) -> None:
        self._completion = completion
        self._props = props
        self.props_requests = 0
        self.bodies: list[dict[str, JsonValue]] = []
        self.headers: list[httpx.Headers] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.headers.append(request.headers)
        if request.url.path == "/props":
            self.props_requests += 1
            if isinstance(self._props, int):
                return httpx.Response(self._props, json={"error": {"message": "no props"}})
            return httpx.Response(200, json=self._props)
        assert request.url.path == "/v1/chat/completions"
        self.bodies.append(json.loads(request.content))
        return self._completion() if callable(self._completion) else self._completion

    def client(self, endpoint: EndpointConfig = ENDPOINT) -> OpenAICompatClient:
        return OpenAICompatClient(endpoint, transport=httpx.MockTransport(self))


async def test_streams_text_and_reasoning_and_reads_usage() -> None:
    server = FakeServer(
        sse(
            chunk({"role": "assistant", "content": None}),
            chunk({"reasoning_content": "Let me "}),
            chunk({"reasoning_content": "think."}),
            chunk({"content": "Hel"}),
            chunk({"content": "lo"}),
            chunk(finish="stop"),
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 28,
                    "completion_tokens": 12,
                    "prompt_tokens_details": {"cached_tokens": 22},
                },
            },
            "[DONE]",
        )
    )
    ticks = itertools.count()
    client = OpenAICompatClient(
        ENDPOINT, transport=httpx.MockTransport(server), monotonic=lambda: float(next(ticks))
    )
    deltas: list[tuple[str, str]] = []

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    result = await client.complete(REQUEST, on_delta=on_delta)

    assert deltas == [
        ("reasoning", "Let me "),
        ("reasoning", "think."),
        ("text", "Hel"),
        ("text", "lo"),
    ]
    assert (result.text, result.reasoning, result.finish_reason) == (
        "Hello",
        "Let me think.",
        "stop",
    )
    assert result.usage == Usage(prompt_tokens=28, completion_tokens=12, cached_tokens=22)
    assert (result.ttft_ms, result.total_ms) == (1000.0, 2000.0)
    assert server.bodies == [
        {
            "model": "tiny",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0.2,
            "max_tokens": 1024,
        }
    ]
    await client.close()


async def test_assembles_tool_call_deltas_by_index() -> None:
    def call(index: int, **parts: JsonValue) -> dict[str, JsonValue]:
        return chunk({"tool_calls": [{"index": index, **parts}]})

    server = FakeServer(
        sse(
            call(0, id="a1", type="function", function={"name": "read_file", "arguments": "{"}),
            call(1, id="b2", type="function", function={"name": "run", "arguments": ""}),
            call(0, function={"arguments": '"path":'}),
            call(1, function={"arguments": '{"command":"ls"}'}),
            call(0, function={"arguments": '"a.py"}'}),
            chunk(finish="tool_calls"),
            "[DONE]",
        )
    )
    result = await server.client().complete(REQUEST)

    assert result.tool_calls == (
        RawToolCall(call_id="a1", name="read_file", arguments='{"path":"a.py"}'),
        RawToolCall(call_id="b2", name="run", arguments='{"command":"ls"}'),
    )
    assert result.finish_reason == "tool_calls"


async def test_tool_calls_without_an_index_are_split_by_id() -> None:
    server = FakeServer(
        sse(
            chunk({"tool_calls": [{"id": "a", "function": {"name": "run", "arguments": "{}"}}]}),
            chunk({"tool_calls": [{"function": {"name": "", "arguments": " "}}]}),
            chunk({"tool_calls": [{"id": "b", "function": {"name": "search", "arguments": "{}"}}]}),
            chunk(finish="stop"),
            "[DONE]",
        )
    )
    result = await server.client().complete(REQUEST)

    assert [(call.call_id, call.name, call.arguments) for call in result.tool_calls] == [
        ("a", "run", "{} "),
        ("b", "search", "{}"),
    ]


async def test_llamacpp_is_detected_and_its_extras_are_used() -> None:
    timings = {"cache_n": 396, "prompt_n": 20, "predicted_n": 45, "predicted_ms": 1706.37}
    server = FakeServer(
        sse(
            chunk({"content": "{}"}),
            chunk(finish="stop"),
            {
                "choices": [],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "timings": timings,
            },
            "[DONE]",
        ),
        props=LLAMACPP_PROPS,
    )
    client = server.client()
    schema: dict[str, JsonValue] = {"type": "object"}

    capabilities = await client.capabilities()
    result = await client.complete(
        REQUEST.model_copy(update={"response_schema": schema, "slot_id": 1, "seed": 7})
    )

    assert capabilities.backend == "llamacpp"
    assert (capabilities.context_window, capabilities.slots) == (8192, 2)
    assert capabilities.json_schema
    assert capabilities.slot_pinning
    assert result.usage == Usage(prompt_tokens=416, completion_tokens=45, cached_tokens=396)
    body = server.bodies[0]
    assert body["cache_prompt"] is True
    assert body["id_slot"] == 1
    assert body["seed"] == 7
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "action", "strict": True, "schema": schema},
    }


async def test_llamacpp_without_a_thinking_switch_or_a_slot_sends_neither() -> None:
    server = FakeServer(sse(*TEXT_STREAM), props={**LLAMACPP_PROPS, "chat_template": "plain"})

    await server.client().complete(REQUEST)

    assert "chat_template_kwargs" not in server.bodies[0]
    assert "id_slot" not in server.bodies[0]


async def test_endpoint_settings_override_the_probe() -> None:
    endpoint = ENDPOINT.model_copy(update={"context_window": 4096, "slots": 8})
    capabilities = await FakeServer(sse(), props=LLAMACPP_PROPS).client(endpoint).capabilities()

    assert (capabilities.context_window, capabilities.slots) == (4096, 8)


async def test_a_server_without_props_is_a_generic_one() -> None:
    server = FakeServer(sse(*TEXT_STREAM))
    client = server.client()

    capabilities = await client.capabilities()
    await client.complete(REQUEST)

    assert capabilities.backend == "unknown"
    assert not capabilities.json_schema
    assert not capabilities.slot_pinning
    assert "cache_prompt" not in server.bodies[0]


async def test_the_fallback_to_a_generic_server_is_logged_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = FakeServer(sse(*TEXT_STREAM)).client()

    await client.capabilities()
    await client.capabilities()

    about_props = [record for record in caplog.records if "/props" in record.getMessage()]
    assert [record.levelname for record in about_props] == ["WARNING"]


@pytest.mark.parametrize("props", [404, {"total_slots": 2}], ids=["not_found", "no_settings"])
async def test_an_endpoint_configured_as_llamacpp_whose_props_cannot_be_read_is_a_fault(
    props: dict[str, JsonValue] | int,
) -> None:
    endpoint = ENDPOINT.model_copy(update={"backend": "llamacpp"})
    client = FakeServer(sse(*TEXT_STREAM), props=props).client(endpoint)

    with pytest.raises(ModelError) as failure:
        await client.capabilities()

    assert (failure.value.kind, failure.value.retryable) == ("bad_response", True)
    assert "/props" in str(failure.value)


async def test_a_configured_backend_is_not_probed() -> None:
    server = FakeServer(sse(*TEXT_STREAM), props=LLAMACPP_PROPS)
    client = server.client(ENDPOINT.model_copy(update={"backend": "vllm", "context_window": 32768}))

    capabilities = await client.capabilities()

    assert (capabilities.backend, capabilities.context_window) == ("vllm", 32768)
    assert server.props_requests == 0


async def test_the_probe_runs_once() -> None:
    server = FakeServer(lambda: sse(*TEXT_STREAM), props=LLAMACPP_PROPS)
    client = server.client()

    await asyncio.gather(client.capabilities(), client.capabilities())
    await client.complete(REQUEST)
    await client.complete(REQUEST)

    assert server.props_requests == 1


async def test_a_failed_probe_is_retryable_and_not_cached() -> None:
    answers = iter([httpx.Response(503, json={"error": {"message": "Loading model"}})])

    def handler(request: httpx.Request) -> httpx.Response:
        return next(answers, httpx.Response(200, json=LLAMACPP_PROPS))

    client = OpenAICompatClient(ENDPOINT, transport=httpx.MockTransport(handler))

    with pytest.raises(ModelError) as failure:
        await client.capabilities()
    assert (failure.value.kind, failure.value.retryable) == ("server_error", True)
    assert (await client.capabilities()).backend == "llamacpp"


class Switchable:
    """A model server that can be made to answer everything with one status, or not at all."""

    def __init__(self, props: dict[str, JsonValue] | None) -> None:
        self._props = props
        self.status: int | None = 200
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        if self.status is None:
            raise httpx.ConnectError("connection refused")
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "Loading model"}})
        if request.url.path == "/props" and self._props is None:
            return httpx.Response(404)
        return httpx.Response(200, json=self._props or {"data": []})

    def client(self, endpoint: EndpointConfig = ENDPOINT) -> OpenAICompatClient:
        return OpenAICompatClient(endpoint, transport=httpx.MockTransport(self))


@pytest.mark.parametrize(
    ("props", "path"), [(LLAMACPP_PROPS, "/props"), (None, "/v1/models")], ids=["llamacpp", "other"]
)
async def test_a_check_asks_the_server_every_time_and_not_the_cached_probe(
    props: dict[str, JsonValue] | None, path: str
) -> None:
    server = Switchable(props)
    client = server.client()
    await client.check()

    server.status = None
    with pytest.raises(ModelError) as failure:
        await client.check()
    assert failure.value.kind == "connection"
    assert (await client.capabilities()).slots == (2 if props else None)  # still known

    server.status = 200
    await client.check()
    assert server.asked == ["/props", path, path, path]


@pytest.mark.parametrize(("status", "is_up"), [(401, True), (403, True), (404, True), (503, False)])
async def test_any_answer_but_a_server_error_shows_that_the_server_is_up(
    status: int, is_up: bool
) -> None:
    """A key may be good for completions and not for the list of models."""
    server = Switchable(None)
    server.status = status
    client = server.client(ENDPOINT.model_copy(update={"backend": "openai"}))

    if is_up:
        await client.check()
    else:
        with pytest.raises(ModelError):
            await client.check()
    assert server.asked == ["/v1/models"]


async def test_messages_and_tools_use_the_openai_wire_format() -> None:
    server = FakeServer(sse(*TEXT_STREAM))
    spec = ToolSpec(
        name="read_file",
        description="Read a file.",
        parameters={"type": "object", "properties": {"path": {"type": "string"}}},
    )
    request = ModelRequest(
        model="tiny",
        messages=(
            ChatMessage(role="system", content="s"),
            ChatMessage(
                role="assistant",
                tool_calls=(ToolCall(call_id="c1", name="read_file", args={"path": "é.py"}),),
            ),
            ChatMessage(role="tool", tool_call_id="c1", content="1: x"),
        ),
        tools=(spec,),
    )

    await server.client().complete(request)

    body = server.bodies[0]
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path": "é.py"}'},
                }
            ],
        },
        {"role": "tool", "content": "1: x", "tool_call_id": "c1"},
    ]
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file.",
                "parameters": spec.parameters,
            },
        }
    ]


async def test_tool_call_arguments_are_sent_with_sorted_keys() -> None:
    server = FakeServer(sse(*TEXT_STREAM))

    def request(args: dict[str, JsonValue]) -> ModelRequest:
        call = ToolCall(call_id="c1", name="edit_file", args=args)
        return ModelRequest(
            model="tiny",
            messages=(
                ChatMessage(role="user", content="fix it"),
                ChatMessage(role="assistant", tool_calls=(call,)),
                ChatMessage(role="tool", tool_call_id="c1", content="Edited."),
            ),
        )

    client = server.client()
    await client.complete(request({"path": "a.py", "old_text": "1", "new_text": {"b": 1, "a": 2}}))
    await client.complete(request({"new_text": {"a": 2, "b": 1}, "old_text": "1", "path": "a.py"}))

    sent = [body["messages"] for body in server.bodies]
    assert sent[0] == sent[1]
    assert sent[0][1]["tool_calls"][0]["function"]["arguments"] == (
        '{"new_text": {"a": 2, "b": 1}, "old_text": "1", "path": "a.py"}'
    )


@pytest.mark.parametrize(
    ("status", "body", "kind", "retryable"),
    [
        (429, {"error": {"message": "slow down"}}, "rate_limited", True),
        (500, {"error": {"message": "boom"}}, "server_error", True),
        (503, {"error": "Loading model"}, "server_error", True),
        (400, {"error": {"message": "bad", "type": "invalid_request_error"}}, "bad_request", False),
        (401, {"error": {"message": "no key"}}, "bad_request", False),
        (404, "not found", "bad_request", False),
        (500, {"error": {"message": "JSON schema error at #/v: bad"}}, "bad_request", False),
        (
            400,
            {"error": {"message": "too long", "type": "exceed_context_size_error"}},
            "context_overflow",
            False,
        ),
    ],
)
async def test_http_errors_say_whether_to_retry(
    status: int, body: JsonValue, kind: str, retryable: bool
) -> None:
    server = FakeServer(httpx.Response(status, json=body))

    with pytest.raises(ModelError) as failure:
        await server.client().complete(REQUEST)

    assert (failure.value.kind, failure.value.retryable) == (kind, retryable)
    assert f"HTTP {status}" in str(failure.value)


@pytest.mark.parametrize(
    ("fault", "kind"),
    [
        (httpx.ConnectError("refused"), "connection"),
        (httpx.RemoteProtocolError("peer closed"), "connection"),
        (httpx.ReadTimeout("slow"), "timeout"),
    ],
)
async def test_transport_faults_are_retryable(fault: Exception, kind: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/props":
            return httpx.Response(404)
        raise fault

    client = OpenAICompatClient(ENDPOINT, transport=httpx.MockTransport(handler))

    with pytest.raises(ModelError) as failure:
        await client.complete(REQUEST)

    assert (failure.value.kind, failure.value.retryable) == (kind, True)


@pytest.mark.parametrize(
    ("events", "kind"),
    [
        ((chunk({"content": "half"}),), "bad_response"),
        ((chunk({"content": "half"}), "{not json"), "bad_response"),
        ((chunk({"content": "half"}), {"error": {"message": "slot failed"}}), "server_error"),
    ],
)
async def test_a_broken_stream_is_a_retryable_fault(events: tuple[Event, ...], kind: str) -> None:
    with pytest.raises(ModelError) as failure:
        await FakeServer(sse(*events)).client().complete(REQUEST)

    assert (failure.value.kind, failure.value.retryable) == (kind, True)


class HangingStream(httpx.AsyncByteStream):
    """Sends one event and then nothing, like a model that is still generating."""

    def __init__(self) -> None:
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield f"data: {json.dumps(chunk({'content': 'first'}))}\n\n".encode()
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


async def test_cancelling_the_call_closes_the_http_stream() -> None:
    stream = HangingStream()
    server = FakeServer(httpx.Response(200, stream=stream))
    started = asyncio.Event()

    async def on_delta(kind: str, text: str) -> None:
        started.set()

    call = asyncio.create_task(server.client().complete(REQUEST, on_delta=on_delta))
    await asyncio.wait_for(started.wait(), timeout=1)
    call.cancel()

    with pytest.raises(asyncio.CancelledError):
        await call
    assert stream.closed


async def test_the_endpoint_timeout_bounds_the_whole_call() -> None:
    stream = HangingStream()
    server = FakeServer(httpx.Response(200, stream=stream))
    client = server.client(ENDPOINT.model_copy(update={"request_timeout_s": 0.02}))

    with pytest.raises(ModelError) as failure:
        await client.complete(REQUEST)

    assert (failure.value.kind, failure.value.retryable) == ("timeout", True)
    assert not failure.value.hung  # it was answering
    assert stream.closed


class PacedStream(httpx.AsyncByteStream):
    """Sends each of these events after a pause."""

    def __init__(self, *events: tuple[float, Event]) -> None:
        self._events = events

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for pause_s, event in self._events:
            await asyncio.sleep(pause_s)
            yield f"data: {event if isinstance(event, str) else json.dumps(event)}\n\n".encode()


@pytest.mark.parametrize(
    ("limits", "waited"),
    [
        ({"first_token_timeout_s": 0.02}, "0.02 s"),
        ({"first_token_timeout_s": 60, "request_timeout_s": 0.03}, "0.03 s"),
    ],
)
async def test_a_server_that_does_not_begin_its_answer_is_given_up_at_the_shorter_limit(
    limits: dict[str, float], waited: str
) -> None:
    # A server may send the role before it has read the prompt. That is not an answer yet.
    stream = PacedStream((0, chunk({"role": "assistant"})), (60, chunk({"content": "late"})))
    server = FakeServer(httpx.Response(200, stream=stream))
    client = server.client(ENDPOINT.model_copy(update=limits))

    with pytest.raises(ModelError, match=f"did not answer within {waited}") as failure:
        await client.complete(REQUEST)

    assert (failure.value.kind, failure.value.retryable) == ("timeout", True)
    assert failure.value.hung


async def test_an_answer_that_has_begun_may_take_longer_than_its_first_token() -> None:
    stream = PacedStream((0, TEXT_STREAM[0]), (0.6, TEXT_STREAM[1]), (0, TEXT_STREAM[2]))
    server = FakeServer(httpx.Response(200, stream=stream))
    client = server.client(ENDPOINT.model_copy(update={"first_token_timeout_s": 0.4}))

    assert (await client.complete(REQUEST)).text == "ok"


async def test_a_server_that_answers_one_of_its_calls_is_not_hung_for_the_others() -> None:
    silent = PacedStream((60, TEXT_STREAM[0]))
    long = PacedStream((0.1, TEXT_STREAM[0]), (60, TEXT_STREAM[1]))
    streams = iter([silent, long])
    server = FakeServer(lambda: httpx.Response(200, stream=next(streams)))
    client = server.client(ENDPOINT.model_copy(update={"request_timeout_s": 0.4}))

    failures = await asyncio.gather(
        client.complete(REQUEST), client.complete(REQUEST), return_exceptions=True
    )

    assert [(failure.kind, failure.hung) for failure in failures] == [("timeout", False)] * 2


async def test_an_answer_from_before_a_call_began_does_not_speak_for_the_server() -> None:
    answers = iter([sse(*TEXT_STREAM), httpx.Response(200, stream=PacedStream((60, "[DONE]")))])
    server = FakeServer(lambda: next(answers))
    client = server.client(ENDPOINT.model_copy(update={"request_timeout_s": 0.05}))
    assert (await client.complete(REQUEST)).text == "ok"

    with pytest.raises(ModelError) as failure:
        await client.complete(REQUEST)

    assert failure.value.hung


async def test_the_api_key_comes_from_the_environment_and_is_never_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("TEST_MODEL_KEY", "sk-very-secret")
    server = FakeServer(httpx.Response(401, json={"error": {"message": "denied"}}))
    client = server.client(ENDPOINT.model_copy(update={"api_key_env": "TEST_MODEL_KEY"}))

    with caplog.at_level(logging.DEBUG), pytest.raises(ModelError) as failure:
        await client.complete(REQUEST)

    assert all(headers["authorization"] == "Bearer sk-very-secret" for headers in server.headers)
    assert "sk-very-secret" not in caplog.text
    assert "sk-very-secret" not in str(failure.value)


def test_a_named_but_missing_api_key_fails_at_construction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TEST_MODEL_KEY", raising=False)

    with pytest.raises(ModelError) as failure:
        OpenAICompatClient(ENDPOINT.model_copy(update={"api_key_env": "TEST_MODEL_KEY"}))

    assert (failure.value.kind, failure.value.retryable) == ("config", False)

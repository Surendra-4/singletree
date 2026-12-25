"""The step runner end to end: what `prepare` builds and what `execute` hands back."""

from __future__ import annotations

import itertools
import json
import math

import pytest

from singletree.actions import DefaultStepRunner
from singletree.actions.prompt import system_text
from singletree.actions.runner import choose_protocol
from singletree.config import EndpointConfig
from singletree.events import Features, SessionConfig, ToolCall
from singletree.protocols import (
    AssistantStep,
    Capabilities,
    ChatMessage,
    DeltaSink,
    ModelError,
    ModelRequest,
    ModelResult,
    PreparedStep,
    RawToolCall,
    RefTable,
    ToolOutcome,
    ToolSpec,
    TranscriptItem,
    UserTurn,
)

ENDPOINT = EndpointConfig(
    name="local", base_url="http://unused/v1", model="tiny", max_output_tokens=512
)
ENFORCING = Capabilities(backend="llamacpp", json_schema=True, slot_pinning=True)
GENERIC = Capabilities()
REFS: RefTable = {"file": ("README.md", "src/app.py")}
TRANSCRIPT: tuple[TranscriptItem, ...] = (
    UserTurn(message_id="m1", text="What does the app print?"),
    AssistantStep(
        call_id="s1",
        reasoning="Read it.",
        calls=(ToolCall(call_id="c1", name="read_file", args={"path": "src/app.py"}),),
    ),
    ToolOutcome(call_id="c1", name="read_file", ok=True, output="1: print(42)"),
)


def prepare(
    tools: tuple[ToolSpec, ...],
    capabilities: Capabilities = ENFORCING,
    config: SessionConfig | None = None,
    transcript: tuple[TranscriptItem, ...] = TRANSCRIPT,
    refs: RefTable = REFS,
    chars_per_token: float = 3.5,
) -> PreparedStep:
    return DefaultStepRunner().prepare(
        endpoint=ENDPOINT,
        capabilities=capabilities,
        config=config or SessionConfig(),
        transcript=transcript,
        tools=tools,
        refs=refs,
        chars_per_token=chars_per_token,
    )


class FakeClient:
    """A model that streams fixed pieces and returns a fixed result."""

    def __init__(self, result: ModelResult, pieces: tuple[tuple[str, str], ...] = ()) -> None:
        self._result = result
        self._pieces = pieces
        self.requests: list[ModelRequest] = []

    async def capabilities(self) -> Capabilities:
        return ENFORCING

    async def complete(
        self, request: ModelRequest, *, on_delta: DeltaSink | None = None
    ) -> ModelResult:
        self.requests.append(request)
        for kind, piece in self._pieces:
            if on_delta is not None:
                await on_delta(kind, piece)
        return self._result

    async def close(self) -> None:
        return None


@pytest.mark.parametrize(
    ("wanted", "capabilities", "protocol"),
    [
        ("auto", ENFORCING, "json"),
        ("auto", GENERIC, "native"),
        ("auto", Capabilities(native_tools=False), "json"),
        ("native", ENFORCING, "native"),
        ("json", GENERIC, "json"),
    ],
)
def test_protocol_selection(wanted: str, capabilities: Capabilities, protocol: str) -> None:
    assert choose_protocol(wanted, capabilities) == protocol


def test_enforced_json_request(tools: tuple[ToolSpec, ...]) -> None:
    prepared = prepare(tools, config=SessionConfig(system_prompt="Be brief.", seed=3))
    request = prepared.request

    assert (prepared.protocol, prepared.enforced, prepared.grounded_params) == ("json", True, 2)
    assert request.model == "tiny"
    assert request.tools == ()
    assert request.response_schema is not None
    assert (request.temperature, request.seed, request.max_tokens) == (0.2, 3, 512)
    assert request.slot_id is None
    assert request.messages == (
        ChatMessage(role="system", content=system_text("Be brief.", "json", tools, enforced=True)),
        ChatMessage(role="user", content="What does the app print?"),
        ChatMessage(
            role="assistant",
            content='{"thought":"Read it.","tool":"read_file","args":{"path":"src/app.py"}}',
        ),
        ChatMessage(role="user", content="Tool result (read_file):\n1: print(42)"),
    )


def test_native_request(tools: tuple[ToolSpec, ...]) -> None:
    prepared = prepare(tools, GENERIC)
    request = prepared.request

    assert (prepared.protocol, prepared.enforced, prepared.grounded_params) == ("native", False, 0)
    assert request.tools == tools
    assert request.response_schema is None
    assert [message.role for message in request.messages] == ["system", "user", "assistant", "tool"]
    assert request.messages[0].content == system_text("", "native", tools, enforced=False)


def test_json_without_enforcement_sends_no_schema_and_grounds_nothing(
    tools: tuple[ToolSpec, ...],
) -> None:
    prepared = prepare(tools, GENERIC, SessionConfig(features=Features(protocol="json")))

    assert (prepared.protocol, prepared.enforced, prepared.grounded_params) == ("json", False, 0)
    assert prepared.request.response_schema is None
    assert prepared.request.tools == ()
    assert "Reply with exactly one JSON object" in prepared.request.messages[0].content


@pytest.mark.parametrize("grounding", ["off", "validate"])
def test_only_constrain_puts_enums_in_the_schema(
    tools: tuple[ToolSpec, ...], grounding: str
) -> None:
    config = SessionConfig(features=Features(grounding=grounding))

    prepared = prepare(tools, config=config)

    assert prepared.enforced
    assert prepared.grounded_params == 0
    assert "enum" not in json.dumps(prepared.request.response_schema)


def test_prepare_is_deterministic(tools: tuple[ToolSpec, ...]) -> None:
    first = prepare(tools)
    second = prepare(tuple(spec.model_copy(deep=True) for spec in tools), refs=dict(REFS))

    assert first.model_dump_json() == second.model_dump_json()
    assert first.request.model_dump_json() == second.request.model_dump_json()
    for digest in (first.system_digest, first.tools_digest, first.messages_digest):
        assert len(digest) == 64
        int(digest, 16)


def test_each_digest_follows_only_its_own_input(tools: tuple[ToolSpec, ...]) -> None:
    base = prepare(tools, GENERIC)
    other_system = prepare(tools, GENERIC, SessionConfig(system_prompt="Be brief."))
    other_tools = prepare(tools[:3], GENERIC)
    other_messages = prepare(tools, GENERIC, transcript=TRANSCRIPT[:1])

    def digests(step: PreparedStep) -> tuple[str, str, str]:
        return step.system_digest, step.tools_digest, step.messages_digest

    assert [a == b for a, b in zip(digests(base), digests(other_system), strict=True)] == [
        False,
        True,
        True,
    ]
    assert [a == b for a, b in zip(digests(base), digests(other_tools), strict=True)] == [
        True,
        False,
        True,
    ]
    assert [a == b for a, b in zip(digests(base), digests(other_messages), strict=True)] == [
        True,
        True,
        False,
    ]


def test_the_token_estimate_is_prompt_characters_over_the_ratio(
    tools: tuple[ToolSpec, ...],
) -> None:
    empty = prepare((), GENERIC, transcript=())
    rough = prepare(tools, GENERIC, chars_per_token=4.0)
    fine = prepare(tools, GENERIC, chars_per_token=2.0)
    longer = prepare(
        tools,
        GENERIC,
        transcript=(*TRANSCRIPT, UserTurn(message_id="m2", text="x" * 400)),
        chars_per_token=4.0,
    )

    assert empty.est_prompt_tokens == math.ceil(
        len(system_text("", "native", (), enforced=False)) / 3.5
    )
    assert fine.est_prompt_tokens in (rough.est_prompt_tokens * 2, rough.est_prompt_tokens * 2 - 1)
    assert longer.est_prompt_tokens - rough.est_prompt_tokens in (100, 101)
    assert prepare(tools[:1], GENERIC).est_prompt_tokens < prepare(tools, GENERIC).est_prompt_tokens


async def test_execute_pins_the_slot_and_streams_a_json_action(
    tools: tuple[ToolSpec, ...],
) -> None:
    raw = '{"thought": "Read it.", "tool": "read_file", "args": {"path": "src/app.py"}}'
    client = FakeClient(
        ModelResult(text=raw), (("reasoning", "srv "), ("text", raw[:20]), ("text", raw[20:]))
    )
    prepared = prepare(tools)
    deltas: list[tuple[str, str]] = []
    ids = (f"call_{n}" for n in itertools.count(1))

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    step = await DefaultStepRunner().execute(
        prepared,
        client,
        config=SessionConfig(),
        tools=tools,
        refs=REFS,
        slot_id=1,
        new_call_id=lambda: next(ids),
        on_delta=on_delta,
    )

    assert client.requests == [prepared.request.model_copy(update={"slot_id": 1})]
    assert [call.call for call in step.calls] == [
        ToolCall(call_id="call_1", name="read_file", args={"path": "src/app.py"})
    ]
    assert deltas[0] == ("reasoning", "srv ")
    assert {kind for kind, _ in deltas} == {"reasoning"}
    assert "".join(text for _, text in deltas[1:]) == "Read it."


async def test_execute_streams_a_final_answer_as_text(tools: tuple[ToolSpec, ...]) -> None:
    raw = '{"thought": "Done.", "final": "It prints 42."}'
    client = FakeClient(ModelResult(text=raw), tuple(("text", char) for char in raw))
    deltas: list[tuple[str, str]] = []

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    step = await DefaultStepRunner().execute(
        prepare(tools),
        client,
        config=SessionConfig(),
        tools=tools,
        refs=REFS,
        slot_id=None,
        new_call_id=lambda: "unused",
        on_delta=on_delta,
    )

    assert (step.text, step.reasoning) == ("It prints 42.", "Done.")
    assert "".join(text for kind, text in deltas if kind == "reasoning") == "Done."
    assert "".join(text for kind, text in deltas if kind == "text") == "It prints 42."


async def test_execute_reads_native_replies_and_passes_deltas_through(
    tools: tuple[ToolSpec, ...],
) -> None:
    call = RawToolCall(call_id="srv", name="read_file", arguments='{"path": "README.md"}')
    client = FakeClient(
        ModelResult(text="Looking.", tool_calls=(call,), finish_reason="tool_calls"),
        (("text", "Look"), ("text", "ing.")),
    )
    deltas: list[tuple[str, str]] = []

    async def on_delta(kind: str, text: str) -> None:
        deltas.append((kind, text))

    step = await DefaultStepRunner().execute(
        prepare(tools, GENERIC),
        client,
        config=SessionConfig(),
        tools=tools,
        refs=REFS,
        slot_id=None,
        new_call_id=lambda: "call_1",
        on_delta=on_delta,
    )

    assert deltas == [("text", "Look"), ("text", "ing.")]
    assert step.text == "Looking."
    assert [call.call for call in step.calls] == [
        ToolCall(call_id="call_1", name="read_file", args={"path": "README.md"})
    ]


async def test_execute_uses_the_session_features(tools: tuple[ToolSpec, ...]) -> None:
    raw = '{"thought": "t", "tool": "Read_File", "args": {"path": "src/app.py"}}'
    config = SessionConfig(features=Features(repair=False))

    step = await DefaultStepRunner().execute(
        prepare(tools, config=config),
        FakeClient(ModelResult(text=raw)),
        config=config,
        tools=tools,
        refs=REFS,
        slot_id=None,
        new_call_id=lambda: "call_1",
    )

    assert step.calls[0].invalid is not None
    assert step.calls[0].invalid.kind == "unknown_tool"


async def test_a_model_fault_is_raised_not_turned_into_a_step(tools: tuple[ToolSpec, ...]) -> None:
    class Failing(FakeClient):
        async def complete(
            self, request: ModelRequest, *, on_delta: DeltaSink | None = None
        ) -> ModelResult:
            raise ModelError("server_error", "boom", retryable=True)

    with pytest.raises(ModelError):
        await DefaultStepRunner().execute(
            prepare(tools),
            Failing(ModelResult()),
            config=SessionConfig(),
            tools=tools,
            refs=REFS,
            slot_id=None,
            new_call_id=lambda: "call_1",
        )

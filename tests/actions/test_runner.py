"""The step runner end to end: what `prepare` builds and what `execute` hands back."""

from __future__ import annotations

import itertools
import json
import math
from pathlib import Path

import pytest
from pydantic import JsonValue

from singletree.actions import DefaultStepRunner
from singletree.actions.prompt import system_text
from singletree.actions.runner import choose_protocol
from singletree.actions.schema import MAX_FORCED_ANSWER_CHARS
from singletree.config import EndpointConfig
from singletree.events import Features, SessionConfig, ToolCall
from singletree.protocols import (
    AssistantStep,
    Capabilities,
    ChatMessage,
    DeltaSink,
    HarnessNote,
    ModelError,
    ModelRequest,
    ModelResult,
    PreparedStep,
    RawToolCall,
    RefTable,
    Step,
    ToolOutcome,
    ToolSpec,
    TranscriptItem,
    UserTurn,
)
from singletree.tools import builtin_registry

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
    final_only: bool = False,
    delegated: bool = False,
) -> PreparedStep:
    return DefaultStepRunner().prepare(
        endpoint=ENDPOINT,
        capabilities=capabilities,
        config=config or SessionConfig(),
        transcript=transcript,
        tools=tools,
        refs=refs,
        chars_per_token=chars_per_token,
        final_only=final_only,
        delegated=delegated,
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


ANSWER_NOW = HarnessNote(text="No tools are available in your next step. Give your final answer.")
# The transcript one step on: the model read the file again, and the stall guard asked for
# the answer.
ASKED_TO_ANSWER: tuple[TranscriptItem, ...] = (
    *TRANSCRIPT,
    AssistantStep(
        call_id="s2",
        reasoning="Once more.",
        calls=(ToolCall(call_id="c2", name="read_file", args={"path": "src/app.py"}),),
    ),
    ToolOutcome(call_id="c2", name="read_file", ok=True, output="1: print(42)"),
    ANSWER_NOW,
)


def test_an_enforced_step_that_may_only_answer_keeps_the_prompt_of_the_step_before(
    tools: tuple[ToolSpec, ...],
) -> None:
    """The server has the earlier prompt cached. It stays a prefix of this one, tool
    descriptions and all: only the schema changes, and the note comes at the end."""
    before = prepare(tools)
    answer = prepare(tools, transcript=ASKED_TO_ANSWER, final_only=True)

    kept = len(before.request.messages)
    assert answer.request.messages[:kept] == before.request.messages
    assert answer.system_digest == before.system_digest
    added = answer.request.messages[kept:]
    assert [message.role for message in added] == ["assistant", "user"]
    assert added[-1].content == (
        f"Tool result (read_file):\n1: print(42)\n\n[harness] {ANSWER_NOW.text}"
    )
    schema = answer.request.response_schema
    assert schema is not None
    assert [branch["required"] for branch in schema["oneOf"]] == [["thought", "final"]]
    assert (answer.request.tools, answer.grounded_params) == ((), 0)
    assert answer.tools_digest == prepare(()).tools_digest != before.tools_digest


@pytest.mark.parametrize("capabilities", [ENFORCING, GENERIC])
def test_a_sub_agents_step_sends_the_prompt_and_tools_of_the_agents(
    capabilities: Capabilities,
) -> None:
    """The model server has the agent's prompt cached, and a sub-agent's begins the same. Only
    an enforced schema can keep it from delegating, so only the schema differs."""
    config = SessionConfig(features=Features(subagents=True))
    registry = builtin_registry()
    offered = (*registry.specs(config), *registry.added(config))
    agent = prepare(offered, capabilities, config)
    sub_agent = prepare(offered, capabilities, config, delegated=True)

    assert sub_agent.request.messages == agent.request.messages
    assert sub_agent.request.tools == agent.request.tools
    assert (sub_agent.system_digest, sub_agent.tools_digest) == (
        agent.system_digest,
        agent.tools_digest,
    )

    def callable_tools(step: PreparedStep) -> list[str]:
        schema = json.loads(json.dumps(step.request.response_schema))
        return [branch["properties"]["tool"]["const"] for branch in schema["oneOf"][:-1]]

    if capabilities.json_schema:
        assert callable_tools(agent) == [spec.name for spec in offered]
        assert callable_tools(sub_agent) == [spec.name for spec in offered[:-1]]
        assert offered[-1].name == "delegate"
    else:
        assert sub_agent.request.response_schema is None
        assert "delegate" in {spec.name for spec in sub_agent.request.tools}


def test_only_an_enforced_step_that_may_only_answer_has_a_bounded_answer(
    tools: tuple[ToolSpec, ...],
) -> None:
    """Where nothing enforces the shape there is no schema to hold a bound: see the next
    test."""

    def answer_text(step: PreparedStep) -> JsonValue:
        schema = step.request.response_schema
        assert schema is not None
        return schema["oneOf"][-1]["properties"]["final"]

    forced = prepare(tools, transcript=ASKED_TO_ANSWER, final_only=True)
    assert answer_text(forced) == {"type": "string", "maxLength": MAX_FORCED_ANSWER_CHARS}
    for unbounded in (prepare(tools, transcript=ASKED_TO_ANSWER), prepare(())):
        assert answer_text(unbounded) == {"type": "string"}


def test_where_no_schema_is_enforced_a_step_that_may_only_answer_is_shown_no_tools(
    tools: tuple[ToolSpec, ...],
) -> None:
    """Nothing but the prompt keeps the model from calling a tool there, so the tools leave
    it, at the price of the cached prefix."""
    asked = SessionConfig(features=Features(protocol="json"))

    native = prepare(tools, GENERIC, transcript=ASKED_TO_ANSWER, final_only=True)
    json_asked = prepare(tools, GENERIC, asked, transcript=ASKED_TO_ANSWER, final_only=True)

    assert (native.request.tools, native.request.response_schema) == ((), None)
    assert native.tools_digest == prepare((), GENERIC).tools_digest
    assert json_asked.request.messages[0].content == system_text("", "json", (), enforced=False)
    assert json_asked.request.response_schema is None


@pytest.mark.parametrize(
    ("protocol", "capabilities", "raw"),
    [
        (
            "native",
            GENERIC,
            '<tool_call>{"name": "read_file", "arguments": {"path": "a"}}</tool_call>',
        ),
        ("json", GENERIC, '{"thought": "t", "tool": "read_file", "args": {"path": "a"}}'),
        ("json", ENFORCING, '{"thought": "t", "tool": "read_file", "args": {"path": "a"}}'),
    ],
)
async def test_a_tool_call_in_a_step_that_may_only_answer_is_invalid(
    tools: tuple[ToolSpec, ...], protocol: str, capabilities: Capabilities, raw: str
) -> None:
    config = SessionConfig(features=Features(protocol=protocol))

    step = await DefaultStepRunner().execute(
        prepare(tools, capabilities, config, final_only=True),
        FakeClient(ModelResult(text=raw)),
        config=config,
        tools=tools,
        refs=REFS,
        slot_id=None,
        new_call_id=lambda: "call_1",
        final_only=True,
    )

    (proposed,) = step.calls
    assert proposed.invalid is not None
    assert proposed.invalid.kind == "unknown_tool"
    assert proposed.invalid.message == 'There is no tool "read_file". Available tools: none.'


# Replies to the forced step, as the 0.8B model sent them on llama.cpp with the bound enforced.
FORCED_REPLIES: dict[str, str] = json.loads(
    Path(__file__).with_name("forced_replies.json").read_text(encoding="utf-8")
)
AT_THE_BOUND = "x" * MAX_FORCED_ANSWER_CHARS


def final_reply(answer: str) -> str:
    return json.dumps({"thought": "t", "final": answer})


async def answered(
    tools: tuple[ToolSpec, ...],
    raw: str,
    *,
    capabilities: Capabilities = ENFORCING,
    final_only: bool = True,
) -> Step:
    config = SessionConfig(features=Features(protocol="json"))
    return await DefaultStepRunner().execute(
        prepare(tools, capabilities, config, ASKED_TO_ANSWER, final_only=final_only),
        FakeClient(ModelResult(text=raw)),
        config=config,
        tools=tools,
        refs=REFS,
        slot_id=None,
        new_call_id=lambda: "call_1",
        final_only=final_only,
    )


async def test_a_forced_answer_that_fills_the_bound_is_recorded_as_cut(
    tools: tuple[ToolSpec, ...],
) -> None:
    """Its two escapes count as one character each, as the grammar counted them."""
    step = await answered(tools, FORCED_REPLIES["filled_the_bound"])

    assert (len(step.text), step.finish_reason) == (MAX_FORCED_ANSWER_CHARS, "length")


async def test_a_forced_answer_is_counted_with_the_spaces_it_ends_in(
    tools: tuple[ToolSpec, ...],
) -> None:
    answer = "x" * (MAX_FORCED_ANSWER_CHARS - 2) + "  "

    step = await answered(tools, final_reply(answer))

    assert (step.text, step.finish_reason) == (answer, "length")


async def test_a_forced_answer_the_grammar_ended_two_short_of_the_bound_is_not_told_apart(
    tools: tuple[ToolSpec, ...],
) -> None:
    step = await answered(tools, FORCED_REPLIES["stopped_two_short_of_the_bound"])

    assert (len(step.text), step.finish_reason) == (MAX_FORCED_ANSWER_CHARS - 2, "stop")


async def test_a_forced_answer_that_ended_on_its_own_is_not_recorded_as_cut(
    tools: tuple[ToolSpec, ...],
) -> None:
    step = await answered(tools, FORCED_REPLIES["ended_on_its_own"])

    assert (len(step.text), step.finish_reason) == (254, "stop")


async def test_a_normal_answer_as_long_as_the_bound_is_not_recorded_as_cut(
    tools: tuple[ToolSpec, ...],
) -> None:
    step = await answered(tools, final_reply(AT_THE_BOUND), final_only=False)

    assert (step.text, step.finish_reason) == (AT_THE_BOUND, "stop")


async def test_an_unenforced_forced_answer_as_long_as_the_bound_is_not_recorded_as_cut(
    tools: tuple[ToolSpec, ...],
) -> None:
    step = await answered(tools, final_reply(AT_THE_BOUND), capabilities=GENERIC)

    assert (step.text, step.finish_reason) == (AT_THE_BOUND, "stop")


async def test_a_forced_answer_longer_than_the_bound_is_not_recorded_as_cut(
    tools: tuple[ToolSpec, ...],
) -> None:
    """A server that takes the schema and ignores its `maxLength` cut nothing."""
    step = await answered(tools, final_reply(AT_THE_BOUND + "x"))

    assert step.finish_reason == "stop"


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


async def test_with_an_empty_reference_table_a_file_that_exists_can_still_be_read(
    tools: tuple[ToolSpec, ...],
) -> None:
    raw = '{"thought": "t", "tool": "read_file", "args": {"path": "out/report.txt"}}'
    native_call = RawToolCall(
        call_id="srv", name="read_file", arguments='{"path": "out/report.txt"}'
    )

    async def exists(kind: str, value: str) -> bool:
        return (kind, value) == ("file", "out/report.txt")

    async def run(capabilities: Capabilities, result: ModelResult, *, ask: bool) -> Step:
        return await DefaultStepRunner().execute(
            prepare(tools, capabilities, refs={}),
            FakeClient(result),
            config=SessionConfig(),
            tools=tools,
            refs={},
            slot_id=None,
            new_call_id=lambda: "call_1",
            exists=exists if ask else None,
        )

    as_json = await run(ENFORCING, ModelResult(text=raw), ask=True)
    as_native = await run(GENERIC, ModelResult(tool_calls=(native_call,)), ask=True)
    unchecked = await run(ENFORCING, ModelResult(text=raw), ask=False)

    for step in (as_json, as_native):
        assert (step.calls[0].invalid, step.calls[0].repairs) == (None, ())
        assert step.calls[0].call.args == {"path": "out/report.txt"}
    assert unchecked.calls[0].invalid is not None
    assert unchecked.calls[0].invalid.kind == "unknown_reference"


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


@pytest.mark.parametrize("capabilities", [ENFORCING, GENERIC])
def test_the_key_order_of_stored_arguments_does_not_change_the_request(
    tools: tuple[ToolSpec, ...], capabilities: Capabilities
) -> None:
    """PostgreSQL returns a call's arguments in another key order than SQLite does."""

    def transcript(args: dict[str, JsonValue]) -> tuple[TranscriptItem, ...]:
        edit = ToolCall(call_id="c1", name="edit_file", args=args)
        return (
            UserTurn(message_id="m1", text="Fix it."),
            AssistantStep(call_id="s1", reasoning="Edit.", calls=(edit,)),
            ToolOutcome(call_id="c1", name="edit_file", ok=True, output="Edited."),
        )

    as_written = prepare(
        tools,
        capabilities,
        transcript=transcript({"path": "src/app.py", "old_text": "41", "new_text": "42"}),
    )
    reordered = prepare(
        tools,
        capabilities,
        transcript=transcript({"new_text": "42", "old_text": "41", "path": "src/app.py"}),
    )

    assert as_written.messages_digest == reordered.messages_digest
    assert as_written.est_prompt_tokens == reordered.est_prompt_tokens
    assert [message.content for message in as_written.request.messages] == [
        message.content for message in reordered.request.messages
    ]

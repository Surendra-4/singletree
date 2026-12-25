"""Reading a model reply in both protocols, with repair and grounding on and off."""

from __future__ import annotations

import asyncio
import itertools
import json
from bisect import bisect_right

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import JsonValue

from singletree.actions.parse import ReplyReader
from singletree.events import ErrorInfo, Features, ProposedCall, ToolCall, Usage
from singletree.protocols import ModelResult, RawToolCall, RefTable, ToolSpec

REFS: RefTable = {"file": ("README.md", "src/app.py", "src/main.py")}


def reader(
    tools: tuple[ToolSpec, ...], refs: RefTable | None = None, **features: str | bool
) -> ReplyReader:
    ids = (f"call_{n}" for n in itertools.count(1))
    return ReplyReader(
        tools, REFS if refs is None else refs, Features(**features), lambda: next(ids)
    )


def native(*calls: tuple[str, str], text: str = "", finish: str = "tool_calls") -> ModelResult:
    return ModelResult(
        text=text,
        tool_calls=tuple(
            RawToolCall(call_id=f"srv{n}", name=name, arguments=arguments)
            for n, (name, arguments) in enumerate(calls)
        ),
        finish_reason=finish,
    )


def proposed(name: str, args: dict[str, JsonValue], *repairs: str, n: int = 1) -> ProposedCall:
    return ProposedCall(call=ToolCall(call_id=f"call_{n}", name=name, args=args), repairs=repairs)


# ---------------------------------------------------------------------------- native


async def test_native_calls_that_are_fine_pass_through(tools: tuple[ToolSpec, ...]) -> None:
    result = ModelResult(
        text="Looking.",
        reasoning="hm",
        tool_calls=(
            RawToolCall(call_id="x", name="read_file", arguments='{"path": "src/app.py"}'),
            RawToolCall(call_id="x", name="run", arguments='{"command": "ls"}'),
        ),
        finish_reason="tool_calls",
        usage=Usage(prompt_tokens=10, completion_tokens=5, cached_tokens=8),
        ttft_ms=12.0,
        total_ms=40.0,
    )

    step = await reader(tools).read_native(result)

    assert step.calls == (
        proposed("read_file", {"path": "src/app.py"}),
        proposed("run", {"command": "ls"}, n=2),
    )
    assert (step.text, step.reasoning, step.finish_reason) == ("Looking.", "hm", "tool_calls")
    assert (step.usage, step.ttft_ms, step.total_ms) == (result.usage, 12.0, 40.0)
    assert (step.raw, step.parse_error) == (None, None)


async def test_native_calls_are_repaired_in_order_and_each_fix_is_noted(
    tools: tuple[ToolSpec, ...],
) -> None:
    result = native(
        ("Read_File", "```json\n{'path': 'src/ap.py', 'max_lines': '20', 'x': 1,}\n```")
    )

    step = await reader(tools).read_native(result)

    assert step.calls == (
        proposed(
            "read_file",
            {"path": "src/app.py", "max_lines": 20},
            "read single-quoted strings",
            "removed a trailing comma",
            "removed a code fence",
            'tool name "Read_File" read as "read_file"',
            'dropped unknown argument "x"',
            'max_lines: "20" read as 20',
            'path: "src/ap.py" read as "src/app.py", the closest known file',
        ),
    )


async def test_native_empty_arguments_mean_no_arguments(tools: tuple[ToolSpec, ...]) -> None:
    step = await reader(tools).read_native(native(("list_files", "")))

    assert step.calls == (proposed("list_files", {}, "read empty arguments as {}"),)


@pytest.mark.parametrize(
    ("name", "arguments", "finish", "kind", "message"),
    [
        (
            "open_file",
            '{"path": "src/app.py"}',
            "tool_calls",
            "unknown_tool",
            'There is no tool "open_file". Available tools: list_files, read_file, search, '
            "write_file, edit_file, run.",
        ),
        (
            "read_file",
            "path=src/app.py",
            "tool_calls",
            "invalid_arguments",
            "The arguments are not a JSON object: no JSON object found.",
        ),
        (
            "write_file",
            '{"path": "a.py", "content": "x = ',
            "length",
            "invalid_arguments",
            "The arguments are not a JSON object: they were cut off at the output limit.",
        ),
        (
            "read_file",
            '{"path": 7}',
            "tool_calls",
            "invalid_arguments",
            'Argument "path" must be of type string, but it is an integer.',
        ),
        (
            "read_file",
            '{"path": "docs/guide.md"}',
            "tool_calls",
            "unknown_reference",
            '"docs/guide.md" is not a known file. Use a file that a tool result has shown.',
        ),
        (
            "read_file",
            '{"path": "src/ap.py"}',
            "tool_calls",
            "unknown_reference",
            '"src/ap.py" is not a known file. Closest: "src/app.py", "src/api.py".',
        ),
    ],
)
async def test_native_calls_that_cannot_run_are_marked_invalid(
    tools: tuple[ToolSpec, ...], name: str, arguments: str, finish: str, kind: str, message: str
) -> None:
    refs = {"file": ("src/app.py", "src/api.py")}

    step = await reader(tools, refs).read_native(native((name, arguments), finish=finish))

    assert len(step.calls) == 1
    assert step.calls[0].call.name == name
    assert step.calls[0].invalid == ErrorInfo(kind=kind, message=message)
    assert step.parse_error is None


QWEN_TEXT_CALL = (
    "Let me read it.\n<tool_call>\n<function=read_file>\n<parameter=path>\nsrc/app.py\n"
    "</parameter>\n<parameter=max_lines>\n20\n</parameter>\n</function>\n</tool_call>"
)


async def test_native_tool_calls_written_as_text_are_recovered(tools: tuple[ToolSpec, ...]) -> None:
    step = await reader(tools).read_native(native(text=QWEN_TEXT_CALL, finish="stop"))

    assert step.calls == (
        proposed(
            "read_file",
            {"path": "src/app.py", "max_lines": 20},
            "read a tool call written as text (<tool_call>)",
            'max_lines: "20" read as 20',
        ),
    )
    assert (step.text, step.raw, step.finish_reason) == (
        "Let me read it.",
        QWEN_TEXT_CALL,
        "tool_calls",
    )


async def test_native_text_that_is_an_unreadable_call_is_a_parse_error(
    tools: tuple[ToolSpec, ...],
) -> None:
    text = "<tool_call>read_file src/app.py</tool_call>"

    step = await reader(tools).read_native(native(text=text, finish="stop"))

    assert (step.text, step.calls) == (text, ())
    assert step.parse_error is not None
    assert step.parse_error.kind == "parse_error"


async def test_native_plain_text_is_the_answer(tools: tuple[ToolSpec, ...]) -> None:
    step = await reader(tools).read_native(native(text="It prints 42.", finish="stop"))

    assert (step.text, step.calls, step.parse_error, step.raw) == ("It prints 42.", (), None, None)
    assert step.finish_reason == "stop"


async def test_native_without_repair_nothing_is_changed(tools: tuple[ToolSpec, ...]) -> None:
    strict = reader(tools, repair=False)

    malformed = await strict.read_native(native(("read_file", "{'path': 'src/app.py',}")))
    miscased = await strict.read_native(native(("Read_File", '{"path": "src/app.py"}')))
    near_miss = await strict.read_native(native(("read_file", '{"path": "src/ap.py"}')))
    as_text = await strict.read_native(native(text=QWEN_TEXT_CALL, finish="stop"))

    assert malformed.calls[0].call.args == {}
    assert malformed.calls[0].invalid is not None
    assert malformed.calls[0].invalid.kind == "invalid_arguments"
    assert miscased.calls[0].call.name == "Read_File"
    assert miscased.calls[0].invalid is not None
    assert miscased.calls[0].invalid.kind == "unknown_tool"
    assert near_miss.calls[0].call.args == {"path": "src/ap.py"}
    assert near_miss.calls[0].invalid is not None
    assert near_miss.calls[0].invalid.kind == "unknown_reference"
    assert all(not step.calls[0].repairs for step in (malformed, miscased, near_miss))
    assert (as_text.text, as_text.calls) == (QWEN_TEXT_CALL, ())
    assert as_text.parse_error is not None


async def test_grounding_off_accepts_any_reference(tools: tuple[ToolSpec, ...]) -> None:
    step = await reader(tools, grounding="off").read_native(
        native(("read_file", '{"path": "anything/at/all.py"}'))
    )

    assert step.calls == (proposed("read_file", {"path": "anything/at/all.py"}),)


@pytest.mark.parametrize("grounding", ["validate", "constrain"])
async def test_grounding_checks_references_after_parsing(
    tools: tuple[ToolSpec, ...], grounding: str
) -> None:
    grounded = reader(tools, {"file": ("src/app.py",)}, grounding=grounding)

    live = await grounded.read_native(native(("read_file", '{"path": "src/app.py"}')))
    near = await grounded.read_native(
        native(("edit_file", '{"path": "src/app.p", "old_text": "a", "new_text": "b"}'))
    )
    new_file = await grounded.read_native(
        native(("write_file", '{"path": "new.py", "content": ""}'))
    )

    assert (live.calls[0].repairs, live.calls[0].invalid) == ((), None)
    assert near.calls[0].call.args["path"] == "src/app.py"
    assert near.calls[0].repairs == (
        'path: "src/app.p" read as "src/app.py", the closest known file',
    )
    assert new_file.calls[0].invalid is None


# ---------------------------------------------------------------------------- json


def action(text: str, reasoning: str = "", finish: str = "stop") -> ModelResult:
    return ModelResult(text=text, reasoning=reasoning, finish_reason=finish)


async def test_json_tool_action(tools: tuple[ToolSpec, ...]) -> None:
    raw = '{"thought": "Read it.", "tool": "read_file", "args": {"path": "src/app.py"}}'

    step = await reader(tools).read_json(action(raw, reasoning="(server reasoning)"))

    assert step.calls == (proposed("read_file", {"path": "src/app.py"}),)
    assert (step.text, step.raw, step.finish_reason) == ("", raw, "tool_calls")
    assert step.reasoning == "(server reasoning)\n\nRead it."


async def test_json_final_action(tools: tuple[ToolSpec, ...]) -> None:
    raw = '{"thought": "Done.", "final": "It prints 42."}'

    step = await reader(tools).read_json(action(raw))

    assert (step.text, step.reasoning, step.calls) == ("It prints 42.", "Done.", ())
    assert (step.raw, step.parse_error, step.finish_reason) == (raw, None, "stop")


@pytest.mark.parametrize(
    ("raw", "args", "repairs"),
    [
        (
            '```json\n{"thought": "t", "tool": "read_file", "args": {"path": "src/app.py",}}\n```',
            {"path": "src/app.py"},
            ("removed a trailing comma", "removed a code fence"),
        ),
        (
            '{"thought": "t", "tool": "read_file", "arguments": {"path": "src/app.py"}}',
            {"path": "src/app.py"},
            ('read "arguments" as "args"',),
        ),
        (
            '{"name": "read_file", "parameters": {"path": "src/app.py"}}',
            {"path": "src/app.py"},
            ('read "name" as "tool"', 'read "parameters" as "args"'),
        ),
        (
            '{"thought": "t", "tool": "read_file", "path": "src/app.py", "max_lines": 5}',
            {"path": "src/app.py", "max_lines": 5},
            ('gathered the arguments written beside "tool"',),
        ),
        (
            '{"thought": "t", "tool": "read_file", "args": {"path": "src/app.py"}, "final": ""}',
            {"path": "src/app.py"},
            (),
        ),
        (
            '{"thought": "t", "tool": "read_file", "args": {"path": "src/app.py"}',
            {"path": "src/app.py"},
            ("closed cut-off brackets",),
        ),
        (
            '<tool_call>\n{"name": "read_file", "arguments": {"path": "src/app.py"}}\n</tool_call>'
            '<tool_call>\n{"name": "run", "arguments": {"command": "ls"}}\n</tool_call>',
            {"path": "src/app.py"},
            (
                "read a tool call written as text (<tool_call>)",
                "kept the first of several tool calls",
            ),
        ),
    ],
)
async def test_json_actions_in_a_near_miss_shape_are_repaired(
    tools: tuple[ToolSpec, ...], raw: str, args: dict[str, JsonValue], repairs: tuple[str, ...]
) -> None:
    step = await reader(tools).read_json(action(raw))

    assert step.calls == (proposed("read_file", args, *repairs),)
    assert step.parse_error is None
    strict = await reader(tools, repair=False).read_json(action(raw))
    assert strict.calls == ()
    assert strict.parse_error is not None
    assert (strict.text, strict.raw) == ("", raw)


async def test_json_final_that_is_not_a_string_is_written_out(tools: tuple[ToolSpec, ...]) -> None:
    step = await reader(tools).read_json(action('{"thought": "6 * 7", "final": 42}'))

    assert (step.text, step.parse_error) == ("42", None)


async def test_json_args_that_are_not_an_object_are_invalid(tools: tuple[ToolSpec, ...]) -> None:
    step = await reader(tools).read_json(
        action('{"thought": "t", "tool": "run", "args": "ls -la"}')
    )

    assert step.calls[0].call == ToolCall(call_id="call_1", name="run", args={})
    assert step.calls[0].invalid == ErrorInfo(
        kind="invalid_arguments", message='"args" must be a JSON object.'
    )


@pytest.mark.parametrize(
    ("raw", "finish", "reason"),
    [
        ("", "stop", "the reply is empty"),
        ("I will read the file now.", "stop", "no JSON object found"),
        (
            '{"thought": "I should read the file."}',
            "stop",
            'the object has neither "tool" nor "final"',
        ),
        (
            '{"thought": "t", "tool": "write_file", "args": {"path": "a.py", "content": "x',
            "length",
            "it was cut off at the output limit, so write less in one reply",
        ),
        (
            '{"thought": "t", "tool": "read_file", "args": {"path": "src/app.py"}',
            "length",
            "it was cut off at the output limit, so write less in one reply",
        ),
        ("<tool_call>read the file</tool_call>", "stop", "the tool call in it is not readable"),
        (
            '{"thought": "I have looked at every fi',
            "length",
            "it was cut off at the output limit, so write less in one reply",
        ),
        (
            '{"thought": "t", "final": ',
            "length",
            "it was cut off at the output limit, so write less in one reply",
        ),
        (
            '{"thought": "t", "final": " ',
            "length",
            "it was cut off at the output limit, so write less in one reply",
        ),
        (
            '{"thought": "t", "tool": "run", "final": "I ran the tests and',
            "length",
            "it was cut off at the output limit, so write less in one reply",
        ),
        ('{"thought": "t", "final": "It prints', "stop", "a string is not closed"),
    ],
)
async def test_json_replies_that_are_not_an_action_are_parse_errors(
    tools: tuple[ToolSpec, ...], raw: str, finish: str, reason: str
) -> None:
    step = await reader(tools).read_json(action(raw, reasoning="server side", finish=finish))

    assert (step.text, step.calls, step.reasoning) == ("", (), "server side")
    assert step.raw == (raw or None)
    assert step.parse_error is not None
    assert step.parse_error.kind == "parse_error"
    assert step.parse_error.message == (
        f"The reply could not be read as a JSON action: {reason}. "
        'Reply with one JSON object: {"thought": "...", "tool": "<name>", "args": {...}} '
        'or {"thought": "...", "final": "<answer>"}.'
    )
    assert step.finish_reason == ("length" if finish == "length" else "stop")


@pytest.mark.parametrize(
    ("raw", "answer"),
    [
        ('{"thought": "All read.", "final": "It prints 42 and then', "It prints 42 and then"),
        ('{"thought": "All read.", "final": "It prints 42."', "It prints 42."),
        ('{"thought": "All read.", "final": "It prints 42." ', "It prints 42."),
        ('```json\n{"thought": "All read.", "final": "Line one.\\nLine tw', "Line one.\nLine tw"),
        ('{"thought": "All read.", "final": "It says \\"hi\\" and \\', 'It says "hi" and '),
        ('{"thought": "All read.", "final": "caf\\u00e9 \\u00e', "café "),
        ('{"thought": "All read.", "final": "Done \\ud83d\\ude00 \\ud83d', "Done \U0001f600 "),
        ('{"thought": "All read.", "final": "Done \\ud83d\\ude0', "Done "),
        ('{"thought": "All read.", "final": "caf\ufffd', "caf"),
    ],
)
async def test_a_final_answer_cut_by_the_output_limit_is_the_answer_as_far_as_it_got(
    tools: tuple[ToolSpec, ...], raw: str, answer: str
) -> None:
    step = await reader(tools).read_json(action(raw, reasoning="server side", finish="length"))

    assert (step.text, step.calls, step.parse_error) == (answer, (), None)
    assert (step.reasoning, step.raw) == ("server side\n\nAll read.", raw)
    assert step.finish_reason == "length"  # how the log and the UI know the answer was cut


async def test_without_repair_a_cut_final_answer_is_a_parse_error(
    tools: tuple[ToolSpec, ...],
) -> None:
    raw = '{"thought": "All read.", "final": "It prints 42 and then'

    step = await reader(tools, repair=False).read_json(action(raw, finish="length"))

    assert (step.text, step.finish_reason) == ("", "length")
    assert step.parse_error is not None


printable = st.characters(codec="utf-8", exclude_characters="\ufffd")


def replies_cut_in_the_answer(
    thought: str, answer: str, *, ascii_only: bool
) -> list[tuple[str, str]]:
    """Every reply that stops inside the final answer or right after it, cut between any two
    bytes, each with the characters of the answer that had arrived whole. With `ascii_only`
    the answer is written in escapes, and without it in multi-byte characters; a server
    decodes a character that is cut between its bytes as U+FFFD."""
    head = f'{{"thought": {json.dumps(thought)}, "final": "'
    written = [json.dumps(char, ensure_ascii=ascii_only)[1:-1].encode() for char in answer]
    body = b"".join(written)
    ends = list(itertools.accumulate(len(piece) for piece in written))
    stopped_inside = [
        (head + body[:cut].decode(errors="replace"), answer[: bisect_right(ends, cut)])
        for cut in range(len(body) + 1)
    ]
    return [*stopped_inside, (head + body.decode() + '"', answer)]


@settings(deadline=None)  # one example reads the reply cut at every byte: hundreds of replies
@given(
    thought=st.text(printable, max_size=20),
    answer=st.text(printable, min_size=1, max_size=30),
    ascii_only=st.booleans(),
)
def test_wherever_a_final_answer_is_cut_what_had_arrived_of_it_is_the_answer(
    thought: str, answer: str, ascii_only: bool
) -> None:
    """Inside an escape sequence and between the bytes of a character too: the half that
    arrived is dropped, and nothing that the model did not write is added."""

    async def read_all() -> None:
        for raw, arrived in replies_cut_in_the_answer(thought, answer, ascii_only=ascii_only):
            step = await reader(()).read_json(action(raw, finish="length"))
            assert (step.calls, step.finish_reason) == ((), "length"), raw
            if arrived.strip():
                assert (step.text, step.reasoning) == (arrived, thought), raw
                assert step.parse_error is None, raw
            else:
                assert step.text == "", raw
                assert step.parse_error is not None, raw

    asyncio.run(read_all())


async def test_json_without_repair_accepts_exactly_the_two_shapes(
    tools: tuple[ToolSpec, ...],
) -> None:
    strict = reader(tools, repair=False)

    call = await strict.read_json(
        action('{"thought": "t", "tool": "read_file", "args": {"path": "src/app.py"}}')
    )
    final = await strict.read_json(action('{"thought": "t", "final": "done"}'))
    wrong_type = await strict.read_json(
        action('{"thought": "t", "tool": "read_file", "args": {"path": "README.md", "depth": 1}}')
    )

    assert call.calls == (proposed("read_file", {"path": "src/app.py"}),)
    assert final.text == "done"
    assert wrong_type.calls[0].call.args == {"path": "README.md", "depth": 1}
    assert wrong_type.calls[0].invalid is not None
    assert wrong_type.calls[0].repairs == ()

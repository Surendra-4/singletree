"""Tool calls written as text are found in each of the forms small models use."""

from __future__ import annotations

import pytest
from pydantic import JsonValue

from singletree.actions.textcalls import has_call_markup, recover_calls

QWEN_XML = (
    "<tool_call>\n<function=read_file>\n<parameter=path>\nsrc/app.py\n</parameter>\n"
    "<parameter=max_lines>\n20\n</parameter>\n</function>\n</tool_call>"
)


@pytest.mark.parametrize(
    ("text", "name", "args", "form"),
    [
        (
            '<tool_call>\n{"name": "read_file", "arguments": {"path": "a.py"}}\n</tool_call>',
            "read_file",
            {"path": "a.py"},
            "<tool_call>",
        ),
        (QWEN_XML, "read_file", {"path": "src/app.py", "max_lines": "20"}, "<tool_call>"),
        (
            '<function=run>{"command": "ls -la"}</function>',
            "run",
            {"command": "ls -la"},
            "<function=...>",
        ),
        ("<function=list_files></function>", "list_files", {}, "<function=...>"),
        (
            '```json\n{"name": "search", "arguments": {"pattern": "TODO"}}\n```',
            "search",
            {"pattern": "TODO"},
            "a fenced JSON object",
        ),
        (
            '{"name": "search", "parameters": {"pattern": "TODO"}}',
            "search",
            {"pattern": "TODO"},
            "a JSON object",
        ),
    ],
)
def test_each_text_form_is_read(
    text: str, name: str, args: dict[str, JsonValue], form: str
) -> None:
    calls, rest = recover_calls(text, allow_cutoff=True)

    assert [(call.name, call.args) for call in calls] == [(name, args)]
    assert calls[0].notes == (f"read a tool call written as text ({form})",)
    assert rest == ""


def test_the_text_around_the_calls_is_kept_and_every_call_is_found() -> None:
    text = (
        "I will look at both files.\n"
        '<tool_call>{"name": "read_file", "arguments": {"path": "a.py"}}</tool_call>\n'
        "<tool_call>{'name': 'read_file', 'arguments': {'path': 'b.py',}}</tool_call>"
    )

    calls, rest = recover_calls(text, allow_cutoff=True)

    assert [call.args for call in calls] == [{"path": "a.py"}, {"path": "b.py"}]
    assert calls[1].notes == (
        "read a tool call written as text (<tool_call>)",
        "read single-quoted strings",
        "removed a trailing comma",
    )
    assert rest == "I will look at both files."


def test_a_call_whose_closing_tag_is_missing_is_still_read() -> None:
    calls, _ = recover_calls(
        '<tool_call>\n{"name": "run", "arguments": {"command": "make"}}', allow_cutoff=True
    )

    assert [(call.name, call.args) for call in calls] == [("run", {"command": "make"})]


def test_parameter_values_keep_their_inner_line_breaks() -> None:
    text = "<function=write_file><parameter=content>\nline 1\n\nline 3\n</parameter></function>"

    calls, _ = recover_calls(text, allow_cutoff=True)

    assert calls[0].args == {"content": "line 1\n\nline 3"}


@pytest.mark.parametrize(
    "text",
    [
        "The answer is 42.",
        '{"answer": 42}',
        '{"name": "Ada", "role": "engineer"}',
        "<tool_call>this is not a call</tool_call>",
        '<tool_call>{"name": "read_file", "arguments": {"path": "src/ma',
    ],
)
def test_text_that_is_not_a_readable_call_is_left_alone(text: str) -> None:
    assert recover_calls(text, allow_cutoff=True) == ((), text)


def test_markup_is_what_tells_a_failed_call_from_an_answer() -> None:
    assert has_call_markup("<tool_call>broken")
    assert has_call_markup("<function=run>")
    assert not has_call_markup('{"name": "Ada"} and prose with <b>tags</b>')

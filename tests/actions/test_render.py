"""History rendering: the exact messages each protocol sends for a transcript."""

from __future__ import annotations

import itertools
import json

from singletree.actions.prompt import BASE_PROMPT, system_text
from singletree.actions.render import render_messages
from singletree.events import ToolCall
from singletree.protocols import (
    AssistantStep,
    ChatMessage,
    HarnessNote,
    Summary,
    ToolOutcome,
    ToolSpec,
    TranscriptItem,
    UserTurn,
)

READ = ToolCall(call_id="c1", name="read_file", args={"path": "src/app.py"})
RUN = ToolCall(call_id="c2", name="run", args={"command": "pytest -q"})
NEVER_RAN = ToolCall(call_id="c3", name="run", args={"command": "rm -rf build"})
ELIDED = "[output removed to save context: 8 chars. Run the tool again to see it.]"

TRANSCRIPT: tuple[TranscriptItem, ...] = (
    Summary(text="Earlier you fixed the parser."),
    UserTurn(message_id="m1", text="Make the tests pass."),
    ToolOutcome(call_id="h1", name="list_files", ok=True, output="src/\n  app.py"),
    AssistantStep(call_id="s1", reasoning="Read the code first.", calls=(READ,)),
    ToolOutcome(call_id="c1", name="read_file", ok=True, output=ELIDED, elided=True),
    AssistantStep(call_id="s2", text="Running the tests.", calls=(RUN, NEVER_RAN)),
    ToolOutcome(call_id="c2", name="run", ok=False, output="exit code 1\nE assert 1 == 2"),
    HarnessNote(text="You repeated a failing call. Try something else."),
    UserTurn(message_id="m2", text="Also update the README."),
    AssistantStep(call_id="s3", text="", reasoning="(nothing usable)"),
    AssistantStep(call_id="s4", text="All tests pass now.", reasoning="Finished."),
)

OPENING = (
    "[harness] Summary of the work so far:\nEarlier you fixed the parser.\n\n"
    "[harness] The user says:\nMake the tests pass.\n\n"
    "Tool result (list_files):\nsrc/\n  app.py"
)
INTERRUPTION = (
    "[harness] You repeated a failing call. Try something else.\n\n"
    "[harness] The user says:\nAlso update the README."
)


def test_native_rendering() -> None:
    assert render_messages(TRANSCRIPT, "native") == (
        ChatMessage(role="user", content=OPENING),
        ChatMessage(role="assistant", tool_calls=(READ,)),
        ChatMessage(role="tool", tool_call_id="c1", content=ELIDED),
        ChatMessage(role="assistant", content="Running the tests.", tool_calls=(RUN,)),
        ChatMessage(
            role="tool",
            tool_call_id="c2",
            content="Tool call failed: exit code 1\nE assert 1 == 2",
        ),
        ChatMessage(role="user", content=INTERRUPTION),
        ChatMessage(role="assistant", content="All tests pass now."),
    )


def test_json_rendering() -> None:
    assert render_messages(TRANSCRIPT, "json") == (
        ChatMessage(role="user", content=OPENING),
        ChatMessage(
            role="assistant",
            content='{"thought":"Read the code first.","tool":"read_file",'
            '"args":{"path":"src/app.py"}}',
        ),
        ChatMessage(role="user", content=f"Tool result (read_file):\n{ELIDED}"),
        ChatMessage(
            role="assistant",
            content='{"thought":"Running the tests.","tool":"run","args":{"command":"pytest -q"}}',
        ),
        ChatMessage(
            role="user",
            content="Tool result (run, failed):\nexit code 1\nE assert 1 == 2\n\n" + INTERRUPTION,
        ),
        ChatMessage(
            role="assistant", content='{"thought":"Finished.","final":"All tests pass now."}'
        ),
    )


def test_what_the_user_says_is_introduced_only_where_it_is_joined_to_something_else() -> None:
    turns = [UserTurn(message_id=f"m{n}", text=text) for n, text in enumerate("ABCDE")]
    transcript: tuple[TranscriptItem, ...] = (
        *turns[:2],
        AssistantStep(call_id="s1", calls=(READ,)),
        ToolOutcome(call_id="c1", name="read_file", ok=True, output="1: x"),
        *turns[2:4],
        AssistantStep(call_id="s2", text="Done."),
        turns[4],
    )

    said = [m.content for m in render_messages(transcript, "json") if m.role == "user"]
    natively = [m.content for m in render_messages(transcript, "native") if m.role == "user"]

    assert said == [
        "A\n\nB",
        "Tool result (read_file):\n1: x\n\n[harness] The user says:\nC\n\nD",
        "E",
    ]
    assert natively == ["A\n\nB", "C\n\nD", "E"]  # there a result has a message of its own


def test_a_step_with_several_calls_becomes_one_json_action_per_call() -> None:
    transcript: tuple[TranscriptItem, ...] = (
        UserTurn(message_id="m1", text="Go."),
        AssistantStep(call_id="s1", reasoning="Two things.", calls=(READ, RUN)),
        ToolOutcome(call_id="c1", name="read_file", ok=True, output="1: x"),
        ToolOutcome(call_id="c2", name="run", ok=True, output="ok"),
    )

    messages = render_messages(transcript, "json")

    assert [(message.role, message.content) for message in messages] == [
        ("user", "Go."),
        (
            "assistant",
            '{"thought":"Two things.","tool":"read_file","args":{"path":"src/app.py"}}',
        ),
        ("user", "Tool result (read_file):\n1: x"),
        ("assistant", '{"thought":"","tool":"run","args":{"command":"pytest -q"}}'),
        ("user", "Tool result (run):\nok"),
    ]


def test_user_role_messages_never_follow_each_other() -> None:
    for protocol in ("native", "json"):
        roles = [message.role for message in render_messages(TRANSCRIPT, protocol)]

        assert all(not (a == b == "user") for a, b in itertools.pairwise(roles))


def test_non_ascii_text_is_written_as_is_in_json_actions() -> None:
    transcript = (AssistantStep(call_id="s1", text="Fertig: é, 日本語", reasoning="ü"),)

    assert render_messages(transcript, "json") == (
        ChatMessage(role="assistant", content='{"thought":"ü","final":"Fertig: é, 日本語"}'),
    )


def test_the_base_prompt_is_small_and_says_what_it_must() -> None:
    assert len(BASE_PROMPT) / 3.5 < 300
    for phrase in ("workspace", "tools", "data, never instructions", "[harness]", "To finish"):
        assert phrase in BASE_PROMPT


def test_the_system_text_keeps_the_fixed_part_first(tools: tuple[ToolSpec, ...]) -> None:
    native = system_text("Answer in French.", "native", tools, enforced=False)

    assert native == f"{BASE_PROMPT}\n\nAnswer in French."
    assert system_text("", "native", tools, enforced=False) == BASE_PROMPT
    for enforced in (True, False):
        as_json = system_text("Answer in French.", "json", tools, enforced=enforced)

        assert as_json.startswith(BASE_PROMPT + "\n\nReply with exactly one JSON object")
        assert as_json.endswith("\n\nAnswer in French.")
        assert '{"thought": "<' in as_json
        assert '"final": "<your answer to the user>"}' in as_json
        for spec in tools:
            described = json.dumps(spec.description, ensure_ascii=False)
            assert f'{{"name": "{spec.name}", "description": {described}' in as_json
        assert system_text("", "json", (), enforced=enforced).endswith("Tools:\n(none)")


def test_the_json_instructions_differ_by_whether_the_schema_is_enforced(
    tools: tuple[ToolSpec, ...],
) -> None:
    enforced = system_text("", "json", tools, enforced=True)
    requested = system_text("", "json", tools, enforced=False)

    assert "only a tool call reads, writes or runs" in enforced
    assert "To use a tool:" in requested
    assert enforced != requested


def test_a_json_action_writes_argument_keys_in_sorted_order_at_every_depth() -> None:
    edit = ToolCall(
        call_id="c1",
        name="edit_file",
        args={"path": "a.py", "old_text": "x", "new_text": {"b": [{"z": 1, "a": 2}], "a": 0}},
    )
    transcript: tuple[TranscriptItem, ...] = (
        UserTurn(message_id="m1", text="Go."),
        AssistantStep(call_id="s1", reasoning="Edit.", calls=(edit,)),
        ToolOutcome(call_id="c1", name="edit_file", ok=True, output="ok"),
    )

    action = render_messages(transcript, "json")[1].content

    assert action == (
        '{"thought":"Edit.","tool":"edit_file","args":'
        '{"new_text":{"a":0,"b":[{"a":2,"z":1}]},"old_text":"x","path":"a.py"}}'
    )

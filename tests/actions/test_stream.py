"""The incremental extractor: `thought` and `final` come out while the JSON is still arriving."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from singletree.actions.stream import ActionStream

TRICKY = 'He said "hi", it\'s \\ and/or\n\tleft \N{GRINNING FACE} é \u2028 {"tool": "x"} done'
TOOL_ACTION = json.dumps(
    {"thought": TRICKY, "tool": "write_file", "args": {"path": "a.py", "content": 'x = "{"\n'}}
)
FINAL_ACTION = json.dumps({"thought": "All done.", "final": TRICKY})


def _collect(pieces: list[str]) -> dict[str, str]:
    stream = ActionStream()
    seen = {"reasoning": "", "text": ""}
    for piece in pieces:
        for kind, content in stream.feed(piece):
            seen[kind] += content
    return seen


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (TOOL_ACTION, {"reasoning": TRICKY, "text": ""}),
        (FINAL_ACTION, {"reasoning": "All done.", "text": TRICKY}),
        (json.dumps({"thought": TRICKY, "final": TRICKY}, ensure_ascii=False), None),
    ],
)
def test_every_chunk_boundary_gives_the_same_content(
    raw: str, expected: dict[str, str] | None
) -> None:
    expected = expected or {"reasoning": TRICKY, "text": TRICKY}

    assert _collect([raw]) == expected
    assert _collect(list(raw)) == expected
    for cut in range(len(raw) + 1):
        assert _collect([raw[:cut], raw[cut:]]) == expected


def test_content_is_handed_on_as_soon_as_it_arrives() -> None:
    stream = ActionStream()

    assert stream.feed('{"thought": "Look') == [("reasoning", "Look")]
    assert stream.feed(" first") == [("reasoning", " first")]
    assert stream.feed('.", "final": "Do') == [("reasoning", "."), ("text", "Do")]
    assert stream.feed('ne."}') == [("text", "ne.")]


def test_an_escape_split_across_pieces_is_held_until_complete() -> None:
    stream = ActionStream()

    assert stream.feed('{"thought": "a\\') == [("reasoning", "a")]
    assert stream.feed("n") == [("reasoning", "\n")]
    assert stream.feed("\\u00") == []
    assert stream.feed("e9") == [("reasoning", "é")]
    assert stream.feed("\\ud83d") == []
    assert stream.feed("\\ude") == []
    assert stream.feed('00"') == [("reasoning", "\N{GRINNING FACE}")]


def test_lone_surrogates_become_the_replacement_character() -> None:
    raw = '{"thought": "a\\ud83db\\ude00c\\ud83d", "final": "ok"}'

    assert _collect([raw]) == {"reasoning": "a\ufffdb\ufffdc\ufffd", "text": "ok"}


def test_other_fields_and_nested_strings_are_not_streamed() -> None:
    raw = json.dumps(
        {
            "thought": "t",
            "tool": "final",
            "args": {"final": "not this", "thought": ["nor this"], "n": 1},
            "extra": "thought",
        }
    )

    assert _collect([raw]) == {"reasoning": "t", "text": ""}


def test_lenient_output_is_streamed_too() -> None:
    raw = "Here's the action:\n```json\n{'thought': 'two\nlines \\d', 'final': \"it's done\",}\n```"

    assert _collect(list(raw)) == {"reasoning": "two\nlines \\d", "text": "it's done"}


@given(st.text(max_size=40), st.text(max_size=40), st.data())
def test_any_text_survives_any_chunking(thought: str, final: str, data: st.DataObject) -> None:
    raw = json.dumps({"thought": thought, "final": final}, ensure_ascii=data.draw(st.booleans()))
    cuts = sorted(data.draw(st.lists(st.integers(0, len(raw)), max_size=6)))
    pieces = [raw[start:end] for start, end in zip([0, *cuts], [*cuts, len(raw)], strict=True)]

    assert _collect(pieces) == {"reasoning": thought, "text": final}

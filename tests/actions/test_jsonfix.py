"""The lenient JSON reader: every fix-up before and after, and what it must never touch."""

from __future__ import annotations

import json

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue

from singletree.actions import jsonfix
from singletree.actions.jsonfix import read_cut_member, read_object

EXPECTED: dict[str, JsonValue] = {"path": "a.py", "lines": [1, 2], "all": True}


@pytest.mark.parametrize(
    ("text", "notes"),
    [
        ('```json\n{"path": "a.py", "lines": [1, 2], "all": true}\n```', [jsonfix.NOTE_FENCE]),
        (
            'Sure, here it is:\n{"path": "a.py", "lines": [1, 2], "all": true}',
            [jsonfix.NOTE_TEXT_BEFORE],
        ),
        (
            '{"path": "a.py", "lines": [1, 2], "all": true}\nThat reads the file.',
            [jsonfix.NOTE_TEXT_AFTER],
        ),
        ('{"path": "a.py", "lines": [1, 2,], "all": true,}', [jsonfix.NOTE_TRAILING_COMMA]),
        ("{'path': 'a.py', 'lines': [1, 2], 'all': true}", [jsonfix.NOTE_SINGLE_QUOTES]),
        ('{"path": "a.py", "lines": [1, 2], "all": True}', [jsonfix.NOTE_PYTHON_LITERAL]),
        ('{"path": "a.py", "lines": [1, 2], "all": true', [jsonfix.NOTE_CUT_OFF]),
        ('{"path": "a.py", "all": true, "lines": [1, 2', [jsonfix.NOTE_CUT_OFF]),
        (
            "Here:\n```\n{'path': 'a.py', 'lines': [1, 2,], 'all': True",
            [
                jsonfix.NOTE_SINGLE_QUOTES,
                jsonfix.NOTE_TRAILING_COMMA,
                jsonfix.NOTE_PYTHON_LITERAL,
                jsonfix.NOTE_CUT_OFF,
                jsonfix.NOTE_FENCE,
                jsonfix.NOTE_TEXT_BEFORE,
            ],
        ),
    ],
)
def test_each_fix_up_gives_the_intended_object_and_a_note(text: str, notes: list[str]) -> None:
    value, made = read_object(text, repair=True, allow_cutoff=True)

    assert value == EXPECTED
    assert sorted(made) == sorted(notes)
    with pytest.raises(json.JSONDecodeError):
        read_object(text, repair=False)


def test_raw_line_breaks_and_unknown_escapes_inside_strings_are_kept() -> None:
    text = '{"content": "line one\nline two\ttabbed", "pattern": "\\d+\\.py", "quote": "it\\\'s"}'

    value, notes = read_object(text, repair=True)

    assert value == {
        "content": "line one\nline two\ttabbed",
        "pattern": "\\d+\\.py",
        "quote": "it's",
    }
    assert set(notes) == {jsonfix.NOTE_RAW_BREAK, jsonfix.NOTE_BAD_ESCAPE}


def test_a_code_fence_inside_a_string_is_content_not_markup() -> None:
    text = '{"content": "```python\nprint(1)\n```",}'

    value, notes = read_object(text, repair=True)

    assert value == {"content": "```python\nprint(1)\n```"}
    assert jsonfix.NOTE_FENCE not in notes


def test_strict_json_is_returned_without_notes() -> None:
    text = ' {"a": {"b": [1, 2.5, null, "x\\u00e9\\n"]}} '

    assert read_object(text, repair=True) == (json.loads(text), ())
    assert read_object(text, repair=False) == (json.loads(text), ())


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ('{"path": "src/ma', "a string is not closed"),
        ('{"path": "a.py", "max_lines": 20', "the JSON is cut off"),
        ('{"path": "a.py", "lines": [1, 2', "the JSON is cut off"),
        ('{"path": "a.py", "content"', "expected ':' after the key"),
        ('{"path": "a.py", "content":', "the JSON stops where a value should be"),
    ],
)
def test_output_cut_by_the_token_limit_is_not_completed(text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        read_object(text, repair=True, allow_cutoff=False)


def test_a_string_that_stops_in_the_middle_is_never_closed() -> None:
    with pytest.raises(ValueError, match="string is not closed"):
        read_object('{"command": "rm -rf build/tmp', repair=True, allow_cutoff=True)


def test_a_named_member_that_was_cut_is_read_as_far_as_it_got() -> None:
    before = {"thought": "Done.", "steps": [1, 2]}

    assert read_cut_member('{"thought": "Done.", "steps": [1, 2], "final": "It pri', "final") == (
        before,
        "It pri",
    )
    assert read_cut_member('{"final": "It prints 42."', "final") == ({}, "It prints 42.")
    assert read_cut_member('{"final": "', "final") == ({}, "")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "It prints 42",
        '{"thought": "Done.", "fin',
        '{"thought": "Done.", "final"',
        '{"thought": "Done.", "final": ',
        '{"thought": "Done.", "final": 42',
        '{"thought": "Done.", "final": "It prints 42.", "more": "te',
        '{"thought": "Done.", "final": "It prints 42."}',
        '{"thought": "Do',
        '{"thought": {"final": "It pri',
        '{"thought": [1, 2 "final": "It pri',
        '{"thought": "Done."}',
        "{'final': 'It pri",
        '{"steps": ' + "[" * 100_000,
    ],
)
def test_text_that_stops_anywhere_else_has_no_cut_member(text: str) -> None:
    assert read_cut_member(text, "final") is None


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("", "no JSON object found"),
        ("no json here", "no JSON object found"),
        ("[1, 2]", "expected a JSON object"),
        ('"just a string"', "expected a JSON object"),
        ('{"a" 1}', "expected ':' after the key"),
        ('{"a": }', "unexpected '}'"),
        ("{a: 1}", "expected a key"),
        ('{"a": NaN}', "unexpected 'N'"),
    ],
)
def test_what_cannot_be_read_raises(text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        read_object(text, repair=True, allow_cutoff=True)


def test_deep_nesting_is_an_error_not_a_crash() -> None:
    with pytest.raises(ValueError, match="nested too deeply"):
        read_object('{"a": ' + "[" * 100_000, repair=True, allow_cutoff=True)


def test_surrogates_are_joined_or_replaced_so_the_text_is_valid_utf8() -> None:
    value, _ = read_object('{"pair": "\\ud83d\\ude00", "lone": "\\ud83dx"}', repair=False)

    assert value == {"pair": "\N{GRINNING FACE}", "lone": "\ufffdx"}


plain_text = st.text(
    alphabet=st.characters(codec="utf-8", exclude_characters="'\"\\`", exclude_categories=["Cc"]),
    max_size=12,
)
json_values = st.recursive(
    st.none() | st.booleans() | st.integers(-(10**6), 10**6) | plain_text,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(plain_text, inner, max_size=4),
    max_leaves=12,
)
json_objects = st.dictionaries(plain_text, json_values, max_size=5)


def _with_trailing_commas(value: JsonValue) -> str:
    if isinstance(value, dict):
        pairs = [f"{json.dumps(key)}: {_with_trailing_commas(item)}" for key, item in value.items()]
        return "{" + ", ".join(pairs) + (", " if pairs else "") + "}"
    if isinstance(value, list):
        items = [_with_trailing_commas(item) for item in value]
        return "[" + ", ".join(items) + (", " if items else "") + "]"
    return json.dumps(value)


@given(json_objects)
def test_valid_json_reads_as_json_loads_reads_it(value: dict[str, JsonValue]) -> None:
    assert read_object(json.dumps(value), repair=True, allow_cutoff=True) == (value, ())


@given(json_objects)
def test_trailing_commas_are_repaired_to_the_same_value(value: dict[str, JsonValue]) -> None:
    assert read_object(_with_trailing_commas(value), repair=True)[0] == value


@given(json_objects)
def test_single_quotes_are_repaired_to_the_same_value(value: dict[str, JsonValue]) -> None:
    quoted = json.dumps(value, ensure_ascii=False).replace('"', "'")

    assert read_object(quoted, repair=True)[0] == value


@given(
    json_objects,
    st.sampled_from(["```json\n{}\n```", "```\n{}```", "Here you go:\n```json\n{}\n```\nDone."]),
)
def test_a_code_fence_is_repaired_to_the_same_value(
    value: dict[str, JsonValue], frame: str
) -> None:
    fenced = frame.replace("{}", json.dumps(value, ensure_ascii=False))

    assert read_object(fenced, repair=True)[0] == value


@given(json_objects)
def test_cut_off_closing_brackets_are_repaired_to_the_same_value(
    value: dict[str, JsonValue],
) -> None:
    text = json.dumps(value, ensure_ascii=False)
    cut = text.rstrip("]}")

    assert read_object(cut or "{", repair=True, allow_cutoff=True)[0] == value

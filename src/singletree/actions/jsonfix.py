"""Reads a JSON object a model wrote, mending the mistakes small models make most often.

Strict JSON is always tried first and comes back untouched. The lenient reader accepts a code
fence or prose around the object, trailing commas, single-quoted strings, raw line breaks and
unknown backslash escapes inside strings, Python literals and, when the caller allows it,
missing closing brackets. A string that stops in the middle is never mended: guessing the rest
of a path or a command is worse than asking the model again.
"""

from __future__ import annotations

import json
import re
import string

from pydantic import JsonValue

_FENCE = "```"
_FENCE_LINE = re.compile(r"```[\w-]*")
_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_ESCAPES = {
    '"': '"',
    "'": "'",
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
_LITERALS: dict[str, JsonValue] = {"true": True, "false": False, "null": None}
_PYTHON_LITERALS: dict[str, JsonValue] = {"True": True, "False": False, "None": None}

NOTE_FENCE = "removed a code fence"
NOTE_TEXT_BEFORE = "dropped text before the JSON"
NOTE_TEXT_AFTER = "dropped text after the JSON"
NOTE_TRAILING_COMMA = "removed a trailing comma"
NOTE_SINGLE_QUOTES = "read single-quoted strings"
NOTE_RAW_BREAK = "escaped a raw line break in a string"
NOTE_BAD_ESCAPE = "kept an unknown backslash escape as written"
NOTE_PYTHON_LITERAL = "read Python literals as JSON"
NOTE_CUT_OFF = "closed cut-off brackets"


def read_object(
    text: str, *, repair: bool, allow_cutoff: bool = False
) -> tuple[dict[str, JsonValue], tuple[str, ...]]:
    """Parse `text` as one JSON object and return it with one note per kind of fix made.

    Without `repair` only strict JSON is accepted. `allow_cutoff` lets missing closing brackets
    be added; pass False when the output was cut by the token limit. Raises ValueError with a
    message a model can act on.
    """
    notes: tuple[str, ...] = ()
    try:
        value: JsonValue = json.loads(text, parse_constant=_refuse_constant)
    except RecursionError:
        raise ValueError("the JSON is nested too deeply") from None
    except ValueError:
        if not repair:
            raise
        try:
            value, notes = _read_lenient(text, allow_cutoff)
        except RecursionError:
            raise ValueError("the JSON is nested too deeply") from None
    value = _well_formed(value)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value, notes


def _refuse_constant(name: str) -> JsonValue:
    raise ValueError(f"{name} is not JSON")


def _read_lenient(text: str, allow_cutoff: bool) -> tuple[JsonValue, tuple[str, ...]]:
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object found")
    notes: dict[str, None] = {}
    parser = _Parser(text, start, allow_cutoff, notes)
    value = parser.value()
    for around, note in ((text[:start], NOTE_TEXT_BEFORE), (text[parser.pos :], NOTE_TEXT_AFTER)):
        if _FENCE in around:
            notes[NOTE_FENCE] = None
        if _FENCE_LINE.sub("", around).strip():
            notes[note] = None
    return value, tuple(notes)


def _well_formed(value: JsonValue) -> JsonValue:
    """Join surrogate pairs written as two escapes and replace lone surrogates, which cannot
    be stored or sent as UTF-8."""
    if isinstance(value, str):
        try:
            value.encode()
        except UnicodeEncodeError:
            return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
        return value
    if isinstance(value, list):
        return [_well_formed(item) for item in value]
    if isinstance(value, dict):
        return {str(_well_formed(key)): _well_formed(item) for key, item in value.items()}
    return value


class _Parser:
    def __init__(self, text: str, pos: int, allow_cutoff: bool, notes: dict[str, None]) -> None:
        self.text = text
        self.pos = pos
        self._allow_cutoff = allow_cutoff
        self._notes = notes

    def value(self) -> JsonValue:
        self._skip_space()
        char = self._peek()
        if char == "{":
            return self._object()
        if char == "[":
            return self._array()
        if char in ('"', "'"):
            return self._string()
        number = _NUMBER.match(self.text, self.pos)
        if number is not None:
            self.pos = number.end()
            digits = number[0]
            return float(digits) if any(mark in digits for mark in ".eE") else int(digits)
        for word, constant in _LITERALS.items():
            if self.text.startswith(word, self.pos):
                self.pos += len(word)
                return constant
        for word, constant in _PYTHON_LITERALS.items():
            if self.text.startswith(word, self.pos):
                self.pos += len(word)
                self._notes[NOTE_PYTHON_LITERAL] = None
                return constant
        if not char:
            raise ValueError("the JSON stops where a value should be")
        raise ValueError(f"unexpected {char!r} at position {self.pos}")

    def _object(self) -> dict[str, JsonValue]:
        self.pos += 1
        result: dict[str, JsonValue] = {}
        while True:
            self._skip_space()
            char = self._peek()
            if not char:
                self._cut_off()
                return result
            if char == "}":
                self.pos += 1
                return result
            if char not in ('"', "'"):
                raise ValueError(f"expected a key at position {self.pos}")
            key = self._string()
            self._skip_space()
            if self._peek() != ":":
                raise ValueError(f"expected ':' after the key {key!r}")
            self.pos += 1
            result[key] = self.value()
            if self._ends("}"):
                return result

    def _array(self) -> list[JsonValue]:
        self.pos += 1
        items: list[JsonValue] = []
        while True:
            self._skip_space()
            char = self._peek()
            if not char:
                self._cut_off()
                return items
            if char == "]":
                self.pos += 1
                return items
            items.append(self.value())
            if self._ends("]"):
                return items

    def _ends(self, closer: str) -> bool:
        """Consume what follows a value. True when that closes the container."""
        self._skip_space()
        char = self._peek()
        if not char:
            self._cut_off()
            return True
        self.pos += 1
        if char == closer:
            return True
        if char != ",":
            raise ValueError(f"expected ',' or {closer!r} at position {self.pos - 1}")
        self._skip_space()
        if self._peek() == closer:
            self._notes[NOTE_TRAILING_COMMA] = None
            self.pos += 1
            return True
        return False

    def _string(self) -> str:
        quote = self.text[self.pos]
        if quote == "'":
            self._notes[NOTE_SINGLE_QUOTES] = None
        self.pos += 1
        pieces: list[str] = []
        while True:
            char = self._peek()
            if not char:
                raise ValueError("a string is not closed")
            self.pos += 1
            if char == quote:
                return "".join(pieces)
            if char == "\\":
                pieces.append(self._escape())
                continue
            if char < " ":
                self._notes[NOTE_RAW_BREAK] = None
            pieces.append(char)

    def _escape(self) -> str:
        char = self._peek()
        if not char:
            raise ValueError("a string is not closed")
        self.pos += 1
        if char in _ESCAPES:
            return _ESCAPES[char]
        code = self.text[self.pos : self.pos + 4]
        if char == "u" and len(code) == 4 and all(digit in string.hexdigits for digit in code):
            self.pos += 4
            return chr(int(code, 16))
        self._notes[NOTE_BAD_ESCAPE] = None
        return "\\" + char

    def _cut_off(self) -> None:
        if not self._allow_cutoff:
            raise ValueError("the JSON is cut off")
        self._notes[NOTE_CUT_OFF] = None

    def _peek(self) -> str:
        return self.text[self.pos : self.pos + 1]

    def _skip_space(self) -> None:
        while self.text[self.pos : self.pos + 1].isspace():
            self.pos += 1

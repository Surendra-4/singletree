"""Streams the `thought` and `final` strings of a JSON action while the object is arriving.

The server sends the action as raw JSON text in arbitrary pieces. Waiting for the closing brace
would show the user nothing until the model is done, so this reads the text one character at a
time and hands on the decoded content of those two strings as it comes. Escapes and surrogate
pairs that are split across pieces are held until they are complete.
"""

from __future__ import annotations

import string
from typing import Literal

DeltaKind = Literal["text", "reasoning"]

_FIELDS: dict[str, DeltaKind] = {"thought": "reasoning", "final": "text"}
_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_REPLACEMENT = "\ufffd"
_HIGH_SURROGATES = range(0xD800, 0xDC00)
_LOW_SURROGATES = range(0xDC00, 0xE000)


class ActionStream:
    def __init__(self) -> None:
        self._depth = 0
        self._quote = ""  # the quote that opened the string being read, empty outside strings
        self._key: list[str] | None = None  # set while reading a key of the action object
        self._field = ""  # the last complete key of the action object
        self._awaiting_value = False
        self._emit: DeltaKind | None = None  # set while reading a string that is streamed
        self._escape: str | None = None  # what follows an unfinished backslash, None outside
        self._high_surrogate: int | None = None
        self._out: list[tuple[DeltaKind, str]] = []

    def feed(self, piece: str) -> list[tuple[DeltaKind, str]]:
        """Take the next piece of raw output and return the decoded content it completes."""
        for char in piece:
            if not self._quote:
                self._structure(char)
            elif self._escape is not None:
                self._continue_escape(self._escape, char)
            elif char == "\\":
                self._escape = ""
            elif char == self._quote:
                self._close_string()
            else:
                self._take(char)
        out, self._out = self._out, []
        return out

    def _structure(self, char: str) -> None:
        if char == "{" or (char == "[" and self._depth):
            self._depth += 1
            self._awaiting_value = False
        elif char in "}]" and self._depth:
            self._depth -= 1
        elif char in "\"'" and self._depth:
            self._quote = char
            if self._depth == 1 and self._awaiting_value:
                self._emit = _FIELDS.get(self._field)
            elif self._depth == 1:
                self._key = []
        elif self._depth == 1 and char == ":":
            self._awaiting_value = True
        elif self._depth == 1 and char == ",":
            self._awaiting_value = False

    def _close_string(self) -> None:
        self._flush_surrogate()
        if self._key is not None:
            self._field = "".join(self._key)
        self._quote = ""
        self._key = None
        self._emit = None
        self._awaiting_value = False

    def _continue_escape(self, pending: str, char: str) -> None:
        if pending.startswith("u"):
            self._escape = pending + char
            if len(self._escape) == 5:
                code = self._escape[1:]
                self._escape = None
                if all(digit in string.hexdigits for digit in code):
                    self._take_code(int(code, 16))
                else:
                    self._take("\\u" + code)
        elif char == "u":
            self._escape = "u"
        else:
            self._escape = None
            self._take(_ESCAPES.get(char, char if char in "\"'\\/" else "\\" + char))

    def _take_code(self, code: int) -> None:
        if code in _LOW_SURROGATES and self._high_surrogate is not None:
            high, self._high_surrogate = self._high_surrogate, None
            self._take(chr(0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00)))
        elif code in _HIGH_SURROGATES:
            self._flush_surrogate()
            self._high_surrogate = code
        else:
            self._take(_REPLACEMENT if code in _LOW_SURROGATES else chr(code))

    def _take(self, text: str) -> None:
        self._flush_surrogate()
        if self._key is not None:
            self._key.append(text)
        elif self._emit is not None:
            if self._out and self._out[-1][0] == self._emit:
                self._out[-1] = (self._emit, self._out[-1][1] + text)
            else:
                self._out.append((self._emit, text))

    def _flush_surrogate(self) -> None:
        """A high surrogate that no low one followed cannot be sent as UTF-8."""
        if self._high_surrogate is not None:
            self._high_surrogate = None
            self._take(_REPLACEMENT)

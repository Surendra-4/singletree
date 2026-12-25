"""Compare a file the agent produced with the expected content.

usage: python3 -I expect_file.py [--trim] ACTUAL EXPECTED

The contents must be identical byte for byte, with one allowance: a single final newline may
be present or absent on either side, because whether a tool ends a file with a newline says
nothing about the answer. Anything else (other whitespace, a sentence around the answer, a
different line order, a symlink in place of the file) fails.

With --trim, for short answers, spaces and tabs at the start and end of each line are ignored
as well: `wc -l` pads its count on some systems, and that says nothing about the answer either.
"""

from __future__ import annotations

import os
import sys


def content(path: str, trim: bool) -> bytes:
    with open(path, "rb") as handle:
        data = handle.read()
    if trim:
        data = b"\n".join(line.strip(b" \t") for line in data.split(b"\n"))
    return data[:-1] if data.endswith(b"\n") else data


def main() -> int:
    arguments = sys.argv[1:]
    trim = arguments[:1] == ["--trim"]
    if trim:
        del arguments[0]
    if len(arguments) != 2:
        sys.stderr.write("usage: expect_file.py [--trim] ACTUAL EXPECTED\n")
        return 2
    actual_path, expected_path = arguments
    if os.path.islink(actual_path) or not os.path.isfile(actual_path):
        sys.stderr.write(f"missing or not a regular file: {actual_path}\n")
        return 1
    actual, expected = content(actual_path, trim), content(expected_path, trim)
    if actual == expected:
        return 0
    sys.stderr.write(f"{actual_path} differs from the expected content\n")
    sys.stderr.write(f"expected: {expected[:400]!r}\n")
    sys.stderr.write(f"actual:   {actual[:400]!r}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

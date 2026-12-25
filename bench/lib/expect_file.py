"""Compare a file the agent produced with the expected content.

usage: python3 -I expect_file.py [--trim] [--crlf] ACTUAL EXPECTED

The contents must be identical byte for byte, with one allowance: a single final newline may
be present or absent on either side, because whether a tool ends a file with a newline says
nothing about the answer. Anything else (other whitespace, a sentence around the answer, a
different line order, a symlink in place of the file) fails.

With --trim, for short answers, spaces and tabs at the start and end of each line are ignored
as well: `wc -l` pads its count on some systems, and that says nothing about the answer either.

With --crlf, CRLF line endings count as plain ones: they are what Python's `csv` module writes
unless told otherwise.
"""

from __future__ import annotations

import os
import sys

FLAGS = {"--trim", "--crlf"}


def content(path: str, flags: set[str]) -> bytes:
    with open(path, "rb") as handle:
        data = handle.read()
    if "--crlf" in flags:
        data = data.replace(b"\r\n", b"\n")
    if "--trim" in flags:
        data = b"\n".join(line.strip(b" \t") for line in data.split(b"\n"))
    return data[:-1] if data.endswith(b"\n") else data


def main() -> int:
    flags = {argument for argument in sys.argv[1:] if argument in FLAGS}
    paths = [argument for argument in sys.argv[1:] if argument not in FLAGS]
    if len(paths) != 2:
        sys.stderr.write("usage: expect_file.py [--trim] [--crlf] ACTUAL EXPECTED\n")
        return 2
    actual_path, expected_path = paths
    if os.path.islink(actual_path) or not os.path.isfile(actual_path):
        sys.stderr.write(f"missing or not a regular file: {actual_path}\n")
        return 1
    actual, expected = content(actual_path, flags), content(expected_path, flags)
    if actual == expected:
        return 0
    sys.stderr.write(f"{actual_path} differs from the expected content\n")
    sys.stderr.write(f"expected: {expected[:400]!r}\n")
    sys.stderr.write(f"actual:   {actual[:400]!r}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

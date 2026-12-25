"""Compare a file the agent produced with the expected content.

usage: python3 -I expect_file.py ACTUAL EXPECTED

The contents must be identical byte for byte, with one allowance: a single final newline may
be present or absent on either side, because whether a tool ends a file with a newline says
nothing about the answer. Anything else (other whitespace, a sentence around the answer, a
different line order, a symlink in place of the file) fails.
"""

from __future__ import annotations

import os
import sys


def content(path: str) -> bytes:
    with open(path, "rb") as handle:
        data = handle.read()
    return data[:-1] if data.endswith(b"\n") else data


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write("usage: expect_file.py ACTUAL EXPECTED\n")
        return 2
    actual_path, expected_path = sys.argv[1], sys.argv[2]
    if os.path.islink(actual_path) or not os.path.isfile(actual_path):
        sys.stderr.write(f"missing or not a regular file: {actual_path}\n")
        return 1
    actual, expected = content(actual_path), content(expected_path)
    if actual == expected:
        return 0
    sys.stderr.write(f"{actual_path} differs from the expected content\n")
    sys.stderr.write(f"expected: {expected[:400]!r}\n")
    sys.stderr.write(f"actual:   {actual[:400]!r}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

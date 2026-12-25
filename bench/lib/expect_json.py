"""Compare a JSON file the agent produced with the expected one.

usage: python3 -I expect_json.py ACTUAL EXPECTED

The two files are compared as parsed JSON: indentation and the order of an object's keys do
not matter, the order of a list's items does.
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write("usage: expect_json.py ACTUAL EXPECTED\n")
        return 2
    actual_path, expected_path = sys.argv[1:]
    with open(expected_path, encoding="utf-8") as handle:
        expected = json.load(handle)
    try:
        with open(actual_path, encoding="utf-8") as handle:
            actual = json.load(handle)
    except (OSError, ValueError) as error:
        sys.stderr.write(f"{actual_path} cannot be read as JSON: {error}\n")
        return 1
    if actual != expected:
        sys.stderr.write(f"{actual_path} differs from the expected content\n")
        sys.stderr.write(f"expected: {json.dumps(expected, sort_keys=True)}\n")
        sys.stderr.write(f"actual:   {json.dumps(actual, sort_keys=True)}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

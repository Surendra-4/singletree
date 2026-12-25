"""Fail unless tickets/index.json holds exactly the expected lists.

The two files are compared as parsed JSON: indentation does not matter, the order of the ids
in each list does.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    with open(os.path.join(HERE, "index.json"), encoding="utf-8") as handle:
        expected = json.load(handle)
    try:
        with open("tickets/index.json", encoding="utf-8") as handle:
            actual = json.load(handle)
    except (OSError, ValueError) as error:
        sys.stderr.write(f"tickets/index.json cannot be read as JSON: {error}\n")
        return 1
    if actual != expected:
        sys.stderr.write("tickets/index.json differs from the expected index\n")
        sys.stderr.write(f"expected: {json.dumps(expected, sort_keys=True)}\n")
        sys.stderr.write(f"actual:   {json.dumps(actual, sort_keys=True)}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Fail unless messages.json holds exactly the expected messages.

The two files are compared as parsed JSON, so indentation and key order do not matter.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    with open(os.path.join(HERE, "messages.json"), encoding="utf-8") as handle:
        expected = json.load(handle)
    try:
        with open("messages.json", encoding="utf-8") as handle:
            actual = json.load(handle)
    except (OSError, ValueError) as error:
        sys.stderr.write(f"messages.json cannot be read as JSON: {error}\n")
        return 1
    if actual != expected:
        sys.stderr.write("messages.json differs from the expected messages\n")
        sys.stderr.write(f"expected: {json.dumps(expected, sort_keys=True)}\n")
        sys.stderr.write(f"actual:   {json.dumps(actual, sort_keys=True)}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

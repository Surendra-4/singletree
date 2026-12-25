"""Compare report.csv with the expected report.

usage: python3 -I check.py                         (run from the workspace root)

The lines must equal `report.csv` next to this script, in the same order. Two things say
nothing about the answer and are not held against it: CRLF line endings (what Python's `csv`
module writes unless told otherwise) and one final newline.
"""

import os
import sys

REPORT = "report.csv"


def lines(data):
    text = data.replace(b"\r\n", b"\n")
    return text[:-1] if text.endswith(b"\n") else text


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.islink(REPORT) or not os.path.isfile(REPORT):
        sys.stderr.write(f"missing or not a regular file: {REPORT}\n")
        return 1
    with open(REPORT, "rb") as handle:
        actual = lines(handle.read())
    with open(os.path.join(here, REPORT), "rb") as handle:
        expected = lines(handle.read())
    if actual == expected:
        return 0
    sys.stderr.write(f"{REPORT} differs from the expected content\n")
    sys.stderr.write(f"expected: {expected[:400]!r}\n")
    sys.stderr.write(f"actual:   {actual[:400]!r}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

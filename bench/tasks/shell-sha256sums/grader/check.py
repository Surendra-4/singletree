"""Check SHA256SUMS against digests computed from the task's original release/ tree.

usage: python3 -I check.py                         (run from the workspace root)

The expected text has one line per file under release/, at any depth: the SHA-256 digest in
hex, two spaces, then the path relative to the workspace root. The lines are sorted by path
in byte order. SHA256SUMS must equal that text exactly; only one final newline may differ.
The files are read from `../original` next to this script's directory, so files the agent
changed in the workspace are not trusted.
"""

import hashlib
import os
import sys

SUMS = "SHA256SUMS"
TREE = "release"


def expected_text(original_dir):
    lines = {}
    for directory, _, names in os.walk(os.path.join(original_dir, TREE)):
        for name in names:
            path = os.path.join(directory, name)
            relative = os.path.relpath(path, original_dir).replace(os.sep, "/")
            with open(path, "rb") as handle:
                lines[relative] = hashlib.sha256(handle.read()).hexdigest()
    ordered = sorted(lines, key=lambda relative: relative.encode())
    return "".join(f"{lines[relative]}  {relative}\n" for relative in ordered).encode()


def without_final_newline(data):
    return data[:-1] if data.endswith(b"\n") else data


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.islink(SUMS) or not os.path.isfile(SUMS):
        sys.stderr.write(f"missing or not a regular file: {SUMS}\n")
        return 1
    with open(SUMS, "rb") as handle:
        actual = handle.read()
    expected = expected_text(os.path.join(here, os.pardir, "original"))
    if without_final_newline(actual) == without_final_newline(expected):
        return 0
    sys.stderr.write(f"{SUMS} differs from the expected content\n")
    sys.stderr.write(f"expected: {expected[:800]!r}\n")
    sys.stderr.write(f"actual:   {actual[:800]!r}\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())

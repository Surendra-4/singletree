"""Fail unless the workspace still equals the task's original files.

usage: python3 -I unchanged.py [ALLOWED ...]       (run from the workspace root)

ALLOWED names what the task let the agent touch: a file path, or a directory path ending in
"/" for everything below it. Every other file must be byte-identical to the original, and no
other file may have been added or deleted. The original files are read from `../original`
next to this script's directory.

Not compared: `.singletree/` (the harness's own directory) and the caches Python and pytest
write when the agent runs the tests (`__pycache__`, `.pytest_cache`). Empty directories are
not compared either, because they cannot change what any file does.
"""

from __future__ import annotations

import os
import sys

IGNORED_DIRS = {"__pycache__", ".pytest_cache"}
HARNESS_DIR = ".singletree"


def tree(root: str) -> dict[str, bytes | None]:
    """Map each file's POSIX path to its bytes; a symlink maps to None so it never matches."""
    found: dict[str, bytes | None] = {}
    for directory, dirnames, filenames in os.walk(root):
        relative = os.path.relpath(directory, root)
        kept = []
        for name in dirnames:
            path = os.path.join(directory, name)
            if name in IGNORED_DIRS or (relative == "." and name == HARNESS_DIR):
                continue
            if os.path.islink(path):
                filenames.append(name)
            else:
                kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            path = os.path.join(directory, name)
            key = os.path.relpath(path, root).replace(os.sep, "/")
            if os.path.islink(path):
                found[key] = None
            else:
                with open(path, "rb") as handle:
                    found[key] = handle.read()
    return found


def allowed(path: str, rules: list[str]) -> bool:
    return any(path.startswith(rule) if rule.endswith("/") else path == rule for rule in rules)


def main() -> int:
    rules = sys.argv[1:]
    here = os.path.dirname(os.path.abspath(__file__))
    original = tree(os.path.join(here, os.pardir, "original"))
    current = tree(os.getcwd())
    problems = []
    for path in sorted(set(original) | set(current)):
        if allowed(path, rules):
            continue
        if path not in current:
            problems.append(f"deleted: {path}")
        elif path not in original:
            problems.append(f"added: {path}")
        elif current[path] is None or current[path] != original[path]:
            problems.append(f"modified: {path}")
    for problem in problems:
        sys.stderr.write(problem + "\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

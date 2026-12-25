"""Put original files back before the grader uses them.

usage: python3 -I restore.py PATH [PATH ...]       (run from the workspace root)

Each PATH is a file or a directory of the task's original workspace. Whatever the agent left
at that path (an edited file, a symlink, a directory with extra files) is removed and the
original is copied in, so tests and fixtures the grader relies on are the ones the task
shipped. The original files are read from `../original` next to this script's directory.
"""

from __future__ import annotations

import os
import shutil
import sys


def remove(path: str) -> None:
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path)


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    original = os.path.join(here, os.pardir, "original")
    for relative in sys.argv[1:]:
        source = os.path.join(original, relative)
        target = os.path.join(os.getcwd(), relative.rstrip("/"))
        if not os.path.exists(source):
            sys.stderr.write(f"not in the original workspace: {relative}\n")
            return 2
        remove(target)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        if os.path.isdir(source):
            shutil.copytree(source, target)
        else:
            shutil.copyfile(source, target)
    return 0


if __name__ == "__main__":
    sys.exit(main())

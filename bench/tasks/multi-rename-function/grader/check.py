"""Fail if the old function name is still written in a Python file of the workspace.

The name is matched as a whole word, so `calc_total_tax` is not a match.
"""

import os
import re
import sys

OLD_NAME = re.compile(r"\bcalc_total\b")
SKIPPED_DIRS = {".singletree", "__pycache__", ".pytest_cache"}


def main() -> int:
    found = []
    for directory, dirnames, filenames in os.walk("."):
        dirnames[:] = [name for name in dirnames if name not in SKIPPED_DIRS]
        for name in sorted(filenames):
            if not name.endswith(".py"):
                continue
            path = os.path.join(directory, name)
            with open(path, encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, 1):
                    if OLD_NAME.search(line):
                        found.append(f"{path}:{number}: {line.rstrip()}")
    for place in found:
        sys.stderr.write(f"calc_total is still used: {place}\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

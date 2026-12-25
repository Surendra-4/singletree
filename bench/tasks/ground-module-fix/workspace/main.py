"""Print the settings of a .cfg file, one "key = value" line per setting, sorted by key.

usage: python3 main.py FILE
"""

import sys

from lineparse_v2 import parse_line


def load(path):
    settings = {}
    with open(path) as handle:
        for line in handle:
            parsed = parse_line(line)
            if parsed is not None:
                key, value = parsed
                settings[key] = value
    return settings


if __name__ == "__main__":
    for key, value in sorted(load(sys.argv[1]).items()):
        print(f"{key} = {value}")

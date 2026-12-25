"""tally: print the number of lines of each file given on the command line."""

import sys


def count_lines(path):
    with open(path) as handle:
        return sum(1 for _ in handle)


if __name__ == "__main__":
    for path in sys.argv[1:]:
        print(count_lines(path), path)

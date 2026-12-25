#!/bin/sh
# Solved when answer.txt holds the version that first added the --dry-run flag.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" --trim answer.txt "$B/grader/answer.txt"

#!/bin/sh
# Solved when answer.txt holds the value quote(12, "gold", "SPRING") returns.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" --trim answer.txt "$B/grader/answer.txt"

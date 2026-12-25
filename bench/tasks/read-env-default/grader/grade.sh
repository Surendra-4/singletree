#!/bin/sh
# Solved when answer.txt holds the variable's name on line 1 and the default on line 2.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" --trim answer.txt "$B/grader/answer.txt"

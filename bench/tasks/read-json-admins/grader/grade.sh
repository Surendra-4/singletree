#!/bin/sh
# Solved when answer.txt lists the emails of the active users with the role admin, sorted.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" --trim answer.txt "$B/grader/answer.txt"

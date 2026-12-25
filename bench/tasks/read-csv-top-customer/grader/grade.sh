#!/bin/sh
# Solved when answer.txt holds the customer with the highest total of paid orders.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" --trim answer.txt "$B/grader/answer.txt"

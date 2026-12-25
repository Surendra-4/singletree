#!/bin/sh
# Solved when records/users.csv is the original with only Dana Whitfield of Lyon (u-1047) set
# to inactive, and no other file changed.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" records/users.csv
python3 -I "$B/lib/expect_file.py" records/users.csv "$B/grader/users.csv"

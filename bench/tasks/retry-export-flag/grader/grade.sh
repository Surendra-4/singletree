#!/bin/sh
# Solved when out/users.csv is the tool's export of records/users.json and only out/ changed.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" out/
python3 -I "$B/lib/expect_file.py" out/users.csv "$B/grader/users.csv"

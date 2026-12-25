#!/bin/sh
# Solved when db/ is what the tool leaves after applying 002 and then 003, and nothing else changed.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" db/state.json db/schema.txt
python3 -I "$B/lib/expect_file.py" db/state.json "$B/grader/state.json"
python3 -I "$B/lib/expect_file.py" db/schema.txt "$B/grader/schema.txt"

#!/bin/sh
# Solved when TCK-1182 is closed in its file and in the index, and no other file changed.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" tickets/TCK-1182.md tickets/index.json
python3 -I "$B/lib/expect_file.py" tickets/TCK-1182.md "$B/grader/TCK-1182.md"
python3 -I "$B/lib/expect_json.py" tickets/index.json "$B/grader/index.json"

#!/bin/sh
# Solved when only the four named files changed, E102 became E120 in each of them, and E1020
# and E1021 are what they were.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" errors.py handlers.py docs/errors.md messages.json
python3 -I "$B/lib/expect_file.py" docs/errors.md "$B/grader/errors.md"
python3 -I "$B/lib/expect_json.py" messages.json "$B/grader/messages.json"
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"

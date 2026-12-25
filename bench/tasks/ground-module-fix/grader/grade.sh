#!/bin/sh
# Solved when lineparse_v2.py is the only file that changed, its parse_line passes the hidden
# tests, and main.py prints the right settings for a file the agent never saw.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" lineparse_v2.py
python3 -I "$B/lib/restore.py" main.py sample.cfg
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"
python3 -I "$B/grader/check.py"

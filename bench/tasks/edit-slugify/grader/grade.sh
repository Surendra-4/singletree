#!/bin/sh
# Solved when textutil.py is the only file that changed and the hidden tests pass.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" textutil.py
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"

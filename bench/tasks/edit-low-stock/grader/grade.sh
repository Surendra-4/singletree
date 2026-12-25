#!/bin/sh
# Solved when inventory.py is the only file that changed and the hidden tests pass.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" inventory.py
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"

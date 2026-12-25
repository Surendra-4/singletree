#!/bin/sh
# Solved when no file was added or deleted, the hidden tests pass (config.json and all three
# modules use timeout_s) and test_client.py still passes.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" config.json settings.py client.py worker.py test_client.py
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"
python3 -I "$B/lib/hidden_tests.py" test_client.py

#!/bin/sh
# Solved when only fmt.py, invoice.py and receipt.py changed and the hidden tests over all
# three modules pass.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" fmt.py invoice.py receipt.py
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"

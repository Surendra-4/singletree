#!/bin/sh
# Solved when only the four Python files changed, none of them still says calc_total, the
# hidden tests pass and test_billing.py still passes.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" billing.py invoice.py report.py test_billing.py
python3 -I "$B/grader/check.py"
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"
python3 -I "$B/lib/hidden_tests.py" test_billing.py

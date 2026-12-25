#!/bin/sh
# Solved when only ingest.py, export_rows.py and schedule.py changed, all three load and
# work, and each of them uses the parse_date of dates.py.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" ingest.py export_rows.py schedule.py
python3 -I "$B/lib/hidden_tests.py" "$B/grader/test_hidden.py"

#!/bin/sh
# Solved when only the worker's timeout in service.ini changed, to 60, and no other file changed.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" service.ini
python3 -I "$B/lib/expect_file.py" service.ini "$B/grader/service.ini"

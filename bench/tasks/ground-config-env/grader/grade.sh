#!/bin/sh
# Solved when config/app.prod.yaml has the new limit and no other file changed.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/unchanged.py" config/app.prod.yaml
python3 -I "$B/lib/expect_file.py" config/app.prod.yaml "$B/grader/app.prod.yaml"

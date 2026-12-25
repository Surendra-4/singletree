#!/bin/sh
# Solved when top_words.sh prints the right words for the sample and for the hidden inputs.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/restore.py" sample.txt
python3 -I "$B/grader/check.py"

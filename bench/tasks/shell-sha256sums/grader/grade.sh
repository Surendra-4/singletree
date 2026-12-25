#!/bin/sh
# Solved when SHA256SUMS lists the digest of every file under release/, sorted by path.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/grader/check.py"

#!/bin/sh
# Solved when backup.tar.gz is a gzip-compressed tar of exactly the *.conf files under etc/.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/grader/check.py"

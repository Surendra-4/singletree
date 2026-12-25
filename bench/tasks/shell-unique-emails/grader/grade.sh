#!/bin/sh
# Solved when emails.txt lists every distinct address, lower-cased, in byte order.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" emails.txt "$B/grader/emails.txt"

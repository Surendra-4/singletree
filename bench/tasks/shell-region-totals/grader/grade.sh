#!/bin/sh
# Solved when report.csv holds the header and each region's revenue, highest first.
set -eu
B=$(cd "$(dirname "$0")/.." && pwd)
python3 -I "$B/lib/expect_file.py" --crlf report.csv "$B/grader/report.csv"

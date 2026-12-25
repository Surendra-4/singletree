#!/bin/sh
set -eu
grep -c ' ERROR \[payments\] ' logs/app.log > answer.txt

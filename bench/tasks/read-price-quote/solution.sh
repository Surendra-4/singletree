#!/bin/sh
set -eu
python3 -c 'from pricing import quote; print(quote(12, "gold", "SPRING"))' > answer.txt

#!/bin/sh
set -eu
sed -n 's/.*<\(.*\)>.*/\1/p' signups.txt | tr 'A-Z' 'a-z' | LC_ALL=C sort -u > emails.txt

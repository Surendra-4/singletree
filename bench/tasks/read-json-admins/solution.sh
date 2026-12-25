#!/bin/sh
set -eu
grep '"role": "admin", "active": true' users.json | sed 's/.*"email": "\([^"]*\)".*/\1/' | sort > answer.txt

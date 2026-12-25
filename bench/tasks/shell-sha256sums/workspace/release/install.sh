#!/bin/sh
# Copy tally into /usr/local/lib/tally.
set -eu
mkdir -p /usr/local/lib/tally
cp app.py config.json /usr/local/lib/tally/

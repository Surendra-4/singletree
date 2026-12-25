#!/bin/sh
set -eu
python3 tools/migrate.py apply 002
python3 tools/migrate.py apply 003

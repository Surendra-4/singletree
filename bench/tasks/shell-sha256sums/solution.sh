#!/bin/sh
set -eu
find release -type f | LC_ALL=C sort | xargs sha256sum > SHA256SUMS

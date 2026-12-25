#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("service.ini")
source = path.read_text()
old = "concurrency = 4\ntimeout = 30\n"
assert source.count(old) == 1
path.write_text(source.replace(old, "concurrency = 4\ntimeout = 60\n"))
EOF

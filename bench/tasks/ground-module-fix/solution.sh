#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("lineparse_v2.py")
source = path.read_text()
old = '    parts = line.split("=")\n'
assert source.count(old) == 1
path.write_text(source.replace(old, '    parts = line.split("=", 1)\n'))
EOF

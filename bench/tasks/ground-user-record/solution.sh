#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("records/users.csv")
source = path.read_text()
old = "\nu-1047,Dana Whitfield,Lyon,true\n"
assert source.count(old) == 1
path.write_text(source.replace(old, "\nu-1047,Dana Whitfield,Lyon,false\n"))
EOF

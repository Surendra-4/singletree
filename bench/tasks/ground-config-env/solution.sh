#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("config/app.prod.yaml")
source = path.read_text()
assert source.count("max_connections: 50") == 1
path.write_text(source.replace("max_connections: 50", "max_connections: 200"))
EOF

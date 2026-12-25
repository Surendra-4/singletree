#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("cart.py")
source = path.read_text()
edits = [
    ('item["price"] * item["qty"]', 'item["price"] * item["quantity"]'),
    ("    return int(total)\n", "    return round(total, 2)\n"),
]
for old, new in edits:
    assert source.count(old) == 1
    source = source.replace(old, new)
path.write_text(source)
EOF

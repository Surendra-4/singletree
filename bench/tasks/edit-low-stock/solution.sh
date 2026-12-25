#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("inventory.py")
source = path.read_text()
old = '''    raise NotImplementedError
'''
new = '''    wanted = [
        item
        for item in items
        if item["qty"] <= threshold and not item.get("discontinued", False)
    ]
    wanted.sort(key=lambda item: (item["qty"], item["sku"]))
    return [item["sku"] for item in wanted]
'''
assert source.count(old) == 1
path.write_text(source.replace(old, new))
EOF

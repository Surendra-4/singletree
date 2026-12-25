#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("statkit.py")
source = path.read_text()
old = '''    middle = len(values) // 2
    return values[middle]
'''
new = '''    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2
'''
assert source.count(old) == 1
path.write_text(source.replace(old, new))
EOF

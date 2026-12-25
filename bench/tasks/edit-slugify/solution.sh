#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("textutil.py")
source = path.read_text()
old = '''    slug = re.sub(r"[^a-z0-9]", "-", slug)
    return slug
'''
new = '''    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    return slug.strip("-")
'''
assert source.count(old) == 1
path.write_text(source.replace(old, new))
EOF

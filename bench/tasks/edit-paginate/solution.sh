#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("paginate.py")
source = path.read_text()
edits = [
    (
        '''    pages = len(items) // per_page
''',
        '''    pages = (len(items) + per_page - 1) // per_page
''',
    ),
    (
        '''        "has_next": page <= pages,
''',
        '''        "has_next": page < pages,
''',
    ),
]
for old, new in edits:
    assert source.count(old) == 1
    source = source.replace(old, new)
path.write_text(source)
EOF

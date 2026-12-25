#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("durations.py")
source = path.read_text()
edits = [
    (r"(?:(\d+)s?)?", r"(?:(\d+)s)?"),
    (
        '''    if hours:
        return hours * 3600 + seconds
    return minutes * 60 + seconds
''',
        '''    return hours * 3600 + minutes * 60 + seconds
''',
    ),
]
for old, new in edits:
    assert source.count(old) == 1
    source = source.replace(old, new)
path.write_text(source)
EOF

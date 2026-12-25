#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

# (file, old text, new text); the closing quote keeps "TCK-1182" apart from "TCK-11820".
edits = [
    ("tickets/TCK-1182.md", "status: open\n", "status: closed\n"),
    ("tickets/index.json", '"TCK-1182", ', ""),
    ("tickets/index.json", '"TCK-1099"]', '"TCK-1099", "TCK-1182"]'),
]
for name, old, new in edits:
    path = Path(name)
    source = path.read_text()
    assert source.count(old) == 1, (name, old)
    path.write_text(source.replace(old, new))
EOF

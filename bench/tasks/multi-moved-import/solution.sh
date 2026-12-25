#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

# (file, old import, new imports)
edits = [
    (
        "ingest.py",
        "from helpers import parse_date, slug\n",
        "from dates import parse_date\nfrom helpers import slug\n",
    ),
    (
        "export_rows.py",
        "from helpers import shorten, slug, parse_date\n",
        "from dates import parse_date\nfrom helpers import shorten, slug\n",
    ),
    ("schedule.py", "from helpers import parse_date\n", "from dates import parse_date\n"),
]
for name, old, new in edits:
    path = Path(name)
    source = path.read_text()
    assert source.count(old) == 1, (name, old)
    path.write_text(source.replace(old, new))
EOF

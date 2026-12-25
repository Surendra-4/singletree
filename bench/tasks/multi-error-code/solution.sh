#!/bin/sh
set -eu
python3 - <<'EOF'
import re
from pathlib import Path

# The whole code only: in E1020 and E1021 a digit follows, so \b does not match there.
old_code = re.compile(r"\bE102\b")
uses = {"errors.py": 2, "handlers.py": 2, "docs/errors.md": 2, "messages.json": 1}
for name, expected in uses.items():
    path = Path(name)
    source, count = old_code.subn("E120", path.read_text())
    assert count == expected, (name, count)
    path.write_text(source)
EOF

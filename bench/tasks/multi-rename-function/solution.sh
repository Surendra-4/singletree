#!/bin/sh
set -eu
python3 - <<'EOF'
import re
from pathlib import Path

# The whole word only: in calc_total_tax a "_" follows, so \b does not match there.
old_name = re.compile(r"\bcalc_total\b")
uses = {"billing.py": 2, "invoice.py": 3, "report.py": 2, "test_billing.py": 3}
for name, expected in uses.items():
    path = Path(name)
    source, count = old_name.subn("compute_total", path.read_text())
    assert count == expected, (name, count)
    path.write_text(source)
EOF

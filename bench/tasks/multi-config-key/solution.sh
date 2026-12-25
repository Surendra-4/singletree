#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

# (file, old text, new text, how often the old text occurs)
edits = [
    ("config.json", '"timeout": 30', '"timeout_s": 30', 1),
    ("settings.py", '"port", "timeout",', '"port", "timeout_s",', 1),
    ("client.py", 'settings["timeout"]', 'settings["timeout_s"]', 1),
    ("client.py", "settings['timeout']", "settings['timeout_s']", 1),
    ("worker.py", 'settings["timeout"]', 'settings["timeout_s"]', 2),
    ("test_client.py", '    "timeout": 12,', '    "timeout_s": 12,', 1),
]
for name, old, new, expected in edits:
    path = Path(name)
    source = path.read_text()
    assert source.count(old) == expected, (name, old, source.count(old))
    path.write_text(source.replace(old, new))
EOF

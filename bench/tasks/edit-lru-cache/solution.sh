#!/bin/sh
set -eu
python3 - <<'EOF'
from pathlib import Path

path = Path("lru.py")
source = path.read_text()
edits = [
    (
        '''        return self._data[key]
''',
        '''        value = self._data.pop(key)
        self._data[key] = value
        return value
''',
    ),
    (
        '''        if len(self._data) >= self.capacity:
''',
        '''        if key not in self._data and len(self._data) >= self.capacity:
''',
    ),
]
for old, new in edits:
    assert source.count(old) == 1
    source = source.replace(old, new)
path.write_text(source)
EOF

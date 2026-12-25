#!/bin/sh
set -eu
python3 - <<'EOF'
import os
import tarfile

with tarfile.open("backup.tar.gz", "w:gz") as archive:
    for directory, _, names in sorted(os.walk("etc")):
        for name in sorted(names):
            if name.endswith(".conf"):
                archive.add(os.path.join(directory, name))
EOF

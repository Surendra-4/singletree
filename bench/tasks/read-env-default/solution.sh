#!/bin/sh
set -eu
python3 - <<'EOF'
import config
import defaults

with open("answer.txt", "w") as handle:
    handle.write(f"{config.env_name('request_timeout')}\n{defaults.REQUEST_TIMEOUT_S}\n")
EOF

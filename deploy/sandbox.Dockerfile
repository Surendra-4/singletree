# The image every session container runs. Build it from the repository root:
#   docker build -t singletree-sandbox:latest -f deploy/sandbox.Dockerfile deploy
# The harness needs only a POSIX shell and python3 (3.9 or newer) in here; the rest is for the
# model's commands. Containers run with a read-only root as the harness's uid, so nothing below
# may depend on writing outside /workspace and /tmp.
FROM debian:trixie-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git python3 ripgrep \
    && rm -rf /var/lib/apt/lists/*

ENV LANG=C.UTF-8
WORKDIR /workspace
CMD ["sleep", "infinity"]

# The image every session container runs. Build it from the repository root:
#   docker build -t singletree-sandbox:latest -f deploy/sandbox.Dockerfile deploy
# The harness needs a POSIX shell, python3 (3.9 or newer) and, for the search tool, ripgrep or
# GNU grep in here; the rest is for the model's commands. Containers run with a read-only root
# as the harness's uid, so nothing below may depend on writing outside /workspace and /tmp.
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979

# python-is-python3 and pytest: models type `python` and `pytest`, and a missing command costs
# them a step.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       ca-certificates git python3 python-is-python3 python3-pytest ripgrep \
    && rm -rf /var/lib/apt/lists/*

ENV LANG=C.UTF-8
WORKDIR /workspace
CMD ["sleep", "infinity"]

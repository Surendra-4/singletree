# syntax=docker/dockerfile:1
# Build from the repository root:
#   docker build -f deploy/Dockerfile -t singletree .

# ---- web UI: built only when the repository has a ui/ directory ---------------------------
FROM node:22-slim AS ui
WORKDIR /build
# The bind mount shows the build context without copying it into a layer. The sources are
# copied without node_modules, so packages built for the host never end up in the image.
# The build may write to ui/dist or straight into the package's static directory.
RUN --mount=type=bind,target=/context \
    mkdir -p /static ui src/singletree/server \
    && if [ -d /context/ui ]; then \
         tar -C /context/ui --exclude=./node_modules --exclude=./dist -cf - . | tar -C ui -xf - \
         && (cd ui && npm ci && npm run build) \
         && if [ -d ui/dist ]; then cp -r ui/dist/. /static/; \
            else cp -r src/singletree/server/static/. /static/; fi; \
       fi

# ---- Python dependencies and the package, in a virtual environment ------------------------
FROM python:3.12-slim AS build
COPY --from=ghcr.io/astral-sh/uv:0.14 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY --from=ui /static/ ./src/singletree/server/static/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# ---- runtime -------------------------------------------------------------------------------
FROM python:3.12-slim
# The docker sandbox driver starts session containers with the docker command-line client.
COPY --from=docker:27-cli /usr/local/bin/docker /usr/local/bin/docker
# Relative paths in the configuration (the defaults are data/...) resolve under the working
# directory, so everything the server keeps is in /var/lib/singletree/data.
WORKDIR /var/lib/singletree
RUN groupadd --gid 10001 singletree \
    && useradd --uid 10001 --gid singletree --no-create-home --home-dir /var/lib/singletree \
       singletree \
    && install -d -o singletree -g singletree data
COPY --from=build /app/.venv /app/.venv
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    SINGLETREE_HOST=0.0.0.0
USER singletree
VOLUME /var/lib/singletree/data
EXPOSE 8642
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request as r; r.urlopen('http://127.0.0.1:' + os.environ.get('SINGLETREE_PORT', '8642') + '/healthz', timeout=2)"
ENTRYPOINT ["singletree"]
CMD ["serve"]

# syntax=docker/dockerfile:1
# Build from the repository root:
#   docker build -f deploy/Dockerfile -t singletree .
# Every image it starts from is pinned by digest, and Dependabot moves the digests. It reads
# only FROM lines, so the images that only give a file are stages too.

FROM ghcr.io/astral-sh/uv:0.14@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv
FROM docker:27-cli@sha256:851f91d241214e7c6db86513b270d58776379aacc5eb9c4a87e5b47115e3065c AS docker-cli
FROM python:3.12-slim@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76 AS python

# ---- web UI: built only when the repository has a ui/ directory ---------------------------
FROM node:22-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS ui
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
FROM python AS build
COPY --from=uv /uv /usr/local/bin/uv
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
FROM python
# The docker sandbox driver starts session containers with the docker command-line client.
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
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
# SIGTERM, which `docker stop` sends, reaches the server itself and ends it in order. That takes
# up to 60 s and Docker kills after 10: use `docker run --stop-timeout 60`.
ENTRYPOINT ["singletree"]
CMD ["serve"]

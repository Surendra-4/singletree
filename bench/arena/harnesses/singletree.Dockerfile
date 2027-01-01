# Singletree on arena-base, from the checked-out repository (the build context is its root):
# the locked dependencies on uv's Python 3.12, the version the server image runs, all under
# /opt/singletree and off PATH. uv is used for the build only.
ARG BASE=arena-base:latest
FROM ghcr.io/astral-sh/uv:0.14@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM ${BASE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/singletree/python \
    UV_PYTHON_PREFERENCE=only-managed \
    UV_PROJECT_ENVIRONMENT=/opt/singletree/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy
WORKDIR /build
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable --python 3.12 \
    && { /opt/singletree/venv/bin/python --version; \
         uv pip freeze --python /opt/singletree/venv/bin/python; } > /opt/singletree/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/singletree /opt/singletree

# mini-swe-agent on arena-base: a virtual environment on the image's own python3 under
# /opt/mini-swe-agent, off PATH, with the package from PyPI at the pinned version and its
# dependencies resolved as of a fixed date. uv is used for the build only.
ARG BASE=arena-base:latest
FROM ghcr.io/astral-sh/uv:0.14@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM ${BASE} AS build
ARG MINI_VERSION
COPY --from=uv /uv /usr/local/bin/uv
RUN uv venv /opt/mini-swe-agent/venv --python /usr/bin/python3 \
    && uv pip install --python /opt/mini-swe-agent/venv/bin/python \
       --exclude-newer 2027-01-02T00:00:00Z "mini-swe-agent==${MINI_VERSION}" \
    && { /opt/mini-swe-agent/venv/bin/python --version; \
         uv pip freeze --python /opt/mini-swe-agent/venv/bin/python; } > /opt/mini-swe-agent/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/mini-swe-agent /opt/mini-swe-agent

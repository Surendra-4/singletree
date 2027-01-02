# OpenCode on arena-base: the CLI from the GitHub release, its Linux x64 build, one
# self-contained binary (Bun) under /opt/opencode, off PATH.
ARG BASE=arena-base:latest
FROM ${BASE} AS build
ADD --checksum=sha256:da3079ad0a80fa2c4c751ac5a14e1d6f7877f2529cbc417a039fe563e7171c60 \
    https://github.com/anomalyco/opencode/releases/download/v2.7.0/opencode-linux-x64.tar.gz \
    /tmp/opencode.tar.gz
RUN mkdir -p /opt/opencode/bin \
    && tar -xzf /tmp/opencode.tar.gz -C /opt/opencode/bin \
    && chmod 755 /opt/opencode/bin/opencode \
    && HOME=/tmp/build-home /opt/opencode/bin/opencode --version > /opt/opencode/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/opencode /opt/opencode

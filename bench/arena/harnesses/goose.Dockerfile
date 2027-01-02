# Goose on arena-base: the CLI from the GitHub release, its static (musl) Linux build, one binary
# under /opt/goose, off PATH. Goose's own Dockerfile gives the glibc build shared libraries
# (libgomp1, libdbus-1-3, libxcb1) the sandbox image does not have; what the static build
# leaves out (the system keyring, local inference, self-update, the models.dev refresh, "code
# mode") is off or unused in the arena's configuration.
ARG BASE=arena-base:latest
FROM ${BASE} AS build
ADD --checksum=sha256:b5e60faa5ba4a90d146ecd2dd49d10a4d87155a0ef87bf12e0069ddae095e5f2 \
    https://github.com/aaif-goose/goose/releases/download/v1.64.0/goose-x86_64-unknown-linux-musl.tar.gz \
    /tmp/goose.tar.gz
RUN mkdir -p /opt/goose/bin \
    && tar -xzf /tmp/goose.tar.gz -C /opt/goose/bin \
    && chmod 755 /opt/goose/bin/goose \
    && HOME=/tmp/build-home /opt/goose/bin/goose --version > /opt/goose/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/goose /opt/goose

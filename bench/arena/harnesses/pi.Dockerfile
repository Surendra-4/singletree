# Pi on arena-base: Node from GitHub's own release of it (actions/node-versions), the package
# from npm at the pinned version, resolved as of a fixed date. Both under /opt/pi, off PATH.
ARG BASE=arena-base:latest
FROM ${BASE} AS build
ARG PI_VERSION
ADD --checksum=sha256:b66ad78c49f585ad681043b560a050821249d567aa3a0af8b38d6b4987677506 \
    https://github.com/actions/node-versions/releases/download/22.24.0-48338058216/node-22.24.0-linux-x64.tar.gz \
    /tmp/node.tar.gz
RUN mkdir -p /opt/pi/node \
    && tar -xzf /tmp/node.tar.gz -C /opt/pi/node --strip-components=1 \
    && rm /tmp/node.tar.gz
ENV PATH=/opt/pi/node/bin:$PATH
RUN npm install --global --prefix /opt/pi/npm --ignore-scripts --no-audit --no-fund \
       --before=2027-01-02T00:00:00Z "@earendil-works/pi-coding-agent@${PI_VERSION}" \
    && { node --version; npm ls --global --prefix /opt/pi/npm --all || true; } > /opt/pi/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/pi /opt/pi

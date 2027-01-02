# little-coder on arena-base: Node from GitHub's own release of it (actions/node-versions), the
# package from npm at the pinned version, resolved as of a fixed date, which gives the Pi it runs
# (^1.11.0) as 1.12.0, the version the pi adapter pins. Both under /opt/little-coder, off PATH.
# little-coder patches Pi's files each time it starts; it is started once here, as root, so the
# patches are in place for the arena user, who cannot write under /opt.
ARG BASE=arena-base:latest
FROM ${BASE} AS build
ARG LITTLE_CODER_VERSION
ADD --checksum=sha256:b66ad78c49f585ad681043b560a050821249d567aa3a0af8b38d6b4987677506 \
    https://github.com/actions/node-versions/releases/download/22.24.0-48338058216/node-22.24.0-linux-x64.tar.gz \
    /tmp/node.tar.gz
RUN mkdir -p /opt/little-coder/node \
    && tar -xzf /tmp/node.tar.gz -C /opt/little-coder/node --strip-components=1 \
    && rm /tmp/node.tar.gz
ENV PATH=/opt/little-coder/node/bin:$PATH
RUN npm install --global --prefix /opt/little-coder/npm --ignore-scripts --no-audit --no-fund \
       --before=2027-01-02T00:00:00Z "little-coder@${LITTLE_CODER_VERSION}" \
    && HOME=/tmp/build-home PI_OFFLINE=1 LITTLE_CODER_NO_UPDATE_CHECK=1 \
       node /opt/little-coder/npm/lib/node_modules/little-coder/bin/little-coder.mjs --version \
    && { node --version; npm ls --global --prefix /opt/little-coder/npm --all || true; } \
       > /opt/little-coder/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/little-coder /opt/little-coder

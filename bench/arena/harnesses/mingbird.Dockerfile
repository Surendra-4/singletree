# Mingbird on arena-base: its source at the release's tag, from GitHub, checked against the
# tag's commit, under /opt/mingbird, off PATH. Its one-shot command needs only Python's standard
# library and runs on the image's python3. The release's Linux download is a build of the
# desktop app (Tk, its own Python 3.12, and a command line that always exits 0), so the source
# is used instead.
ARG BASE=arena-base:latest
FROM ${BASE} AS build
ARG MINGBIRD_VERSION
ARG MINGBIRD_COMMIT
RUN git clone --quiet --depth 1 --branch "v${MINGBIRD_VERSION}" \
       https://github.com/Mingbird/Mingbird-agent.git /opt/mingbird/app \
    && test "$(git -C /opt/mingbird/app rev-parse HEAD)" = "${MINGBIRD_COMMIT}" \
    && rm -rf /opt/mingbird/app/.git \
    && { python3 --version; echo "Mingbird-agent v${MINGBIRD_VERSION} ${MINGBIRD_COMMIT}"; } \
       > /opt/mingbird/VERSIONS.txt

FROM ${BASE}
COPY --from=build /opt/mingbird /opt/mingbird

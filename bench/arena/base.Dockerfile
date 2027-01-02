# arena-base: the sandbox image with a user `arena` whose ids are those of whoever runs the
# arena, so that the files a harness writes in its mounted folders are theirs. Every harness
# image starts from it and adds only its own runtime under /opt/<harness>, off PATH, so the
# model finds the same commands in every harness's container. Built by `python3 -m arena build`.
ARG SANDBOX=singletree-sandbox:latest
FROM ${SANDBOX}
ARG ARENA_UID=1000
ARG ARENA_GID=1000
RUN groupadd --non-unique --gid "${ARENA_GID}" arena \
    && useradd --non-unique --uid "${ARENA_UID}" --gid arena --home-dir /home/arena \
       --no-create-home --shell /bin/bash arena

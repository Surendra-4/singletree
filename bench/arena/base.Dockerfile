# arena-base: the sandbox image with a user `arena` whose ids are those of whoever runs the
# arena, so that the files a harness writes in its mounted folders are theirs. Every harness
# image starts from it and adds only its own runtime under /opt/<harness>, off PATH, so the
# model finds the same commands in every harness's container. Built by `python3 -m arena build`.
ARG SANDBOX=singletree-sandbox:latest
FROM ${SANDBOX}
ARG ARENA_UID=1000
ARG ARENA_GID=1000
# Debian packages a task set from outside needs, for the model's commands and its own scorer
# alike (`--suite lrab`: numpy and Pillow); none for the project's own tasks. The label says
# which, and `arena run` refuses images built for another set.
ARG PACKAGES=""
RUN if [ -n "${PACKAGES}" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends ${PACKAGES} \
        && rm -rf /var/lib/apt/lists/*; \
    fi
LABEL arena.packages="${PACKAGES}"
RUN groupadd --non-unique --gid "${ARENA_GID}" arena \
    && useradd --non-unique --uid "${ARENA_UID}" --gid arena --home-dir /home/arena \
       --no-create-home --shell /bin/bash arena

-- The merged output of model calls in progress, for stream readers that join late. Publishers
-- rewrite a call's rows while it streams and delete them when it ends. Nothing here is needed
-- after a crash, so the table skips the write-ahead log.

CREATE UNLOGGED TABLE bus_inflight (
    session_id TEXT COLLATE "C" NOT NULL,
    call_id    TEXT COLLATE "C" NOT NULL,
    kind       TEXT COLLATE "C" NOT NULL,
    text       TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, call_id, kind)
);

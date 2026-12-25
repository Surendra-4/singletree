-- Times are microseconds since the Unix epoch, UTC: exact, and ordered as integers.

CREATE TABLE tenants (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at INTEGER NOT NULL
) STRICT;

CREATE TABLE api_keys (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    prefix      TEXT NOT NULL,
    secret_hash TEXT NOT NULL UNIQUE,
    created_at  INTEGER NOT NULL
) STRICT;

-- tenant_id is not a foreign key: like the reference store, a session takes any tenant id.
-- pending: the log holds input no worker has processed. A lease is live while lease_until is in
-- the future; pending stays set under a lease and is settled when the worker releases it.
CREATE TABLE sessions (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL,
    title         TEXT NOT NULL,
    config        TEXT NOT NULL,
    head_seq      INTEGER NOT NULL,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL,
    parent_id     TEXT,
    forked_at_seq INTEGER,
    pending       INTEGER NOT NULL DEFAULT 0,
    waiting       INTEGER NOT NULL DEFAULT 0,
    lease_owner   TEXT,
    lease_until   INTEGER,
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL))
) STRICT;

CREATE INDEX sessions_by_tenant ON sessions (tenant_id, id);
CREATE INDEX sessions_claimable ON sessions (updated_at, id) WHERE pending = 1;

CREATE TABLE events (
    session_id TEXT NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    ts         INTEGER NOT NULL,
    data       TEXT NOT NULL,
    PRIMARY KEY (session_id, seq)
) STRICT;

-- One row per append made with a dedupe key: a retry returns events first_seq..last_seq.
CREATE TABLE appends (
    session_id TEXT NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    dedupe_key TEXT NOT NULL,
    first_seq  INTEGER NOT NULL,
    last_seq   INTEGER NOT NULL,
    PRIMARY KEY (session_id, dedupe_key)
) STRICT;

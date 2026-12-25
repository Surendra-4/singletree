-- Ids are compared bytewise (COLLATE "C") so paging by id matches the order ids were made in,
-- whatever the database's locale.

CREATE TABLE tenants (
    id         TEXT COLLATE "C" PRIMARY KEY,
    name       TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE api_keys (
    id          TEXT COLLATE "C" PRIMARY KEY,
    tenant_id   TEXT COLLATE "C" NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    label       TEXT NOT NULL,
    prefix      TEXT NOT NULL,
    secret_hash TEXT COLLATE "C" NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

-- tenant_id is not a foreign key: the built-in tenant of `auth = "none"` has no row.
-- pending: the log holds input no worker has processed. A lease is live while lease_until is in
-- the future; pending stays set under a lease and is settled when the worker releases it.
CREATE TABLE sessions (
    id            TEXT COLLATE "C" PRIMARY KEY,
    tenant_id     TEXT COLLATE "C" NOT NULL,
    title         TEXT NOT NULL,
    config        JSONB NOT NULL,
    head_seq      INTEGER NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    parent_id     TEXT COLLATE "C",
    forked_at_seq INTEGER,
    pending       BOOLEAN NOT NULL DEFAULT FALSE,
    waiting       BOOLEAN NOT NULL DEFAULT FALSE,
    lease_owner   TEXT COLLATE "C",
    lease_until   TIMESTAMPTZ,
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL))
);

CREATE INDEX sessions_by_tenant ON sessions (tenant_id, id DESC);
CREATE INDEX sessions_claimable ON sessions (updated_at, id) WHERE pending;
CREATE INDEX sessions_active ON sessions (tenant_id) WHERE pending OR lease_owner IS NOT NULL;

CREATE TABLE events (
    session_id TEXT COLLATE "C" NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    seq        INTEGER NOT NULL,
    ts         TIMESTAMPTZ NOT NULL,
    data       JSONB NOT NULL,
    PRIMARY KEY (session_id, seq)
);

-- One row per append made with a dedupe key: a retry returns events first_seq..last_seq.
CREATE TABLE appends (
    session_id TEXT COLLATE "C" NOT NULL REFERENCES sessions (id) ON DELETE CASCADE,
    dedupe_key TEXT COLLATE "C" NOT NULL,
    first_seq  INTEGER NOT NULL,
    last_seq   INTEGER NOT NULL,
    PRIMARY KEY (session_id, dedupe_key)
);

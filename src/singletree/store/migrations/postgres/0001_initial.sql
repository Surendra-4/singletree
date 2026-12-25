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

-- tenant_id is not a foreign key: like the reference store, a session takes any tenant id.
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

-- One append in one round trip. Locking the session's row makes appends to it queue up, which
-- keeps seqs gapless, and every statement after the lock sees what earlier appends committed
-- while this one waited. The order of the checks is part of the EventStore contract.
-- outcome: 'appended' (events seq_from..seq_to were stored at stamped_at), 'repeated' (the
-- dedupe key was used before, by the append that stored seq_from..seq_to), 'not_found',
-- 'lease_lost', or 'conflict' (head is the log's real head).
CREATE FUNCTION append_events(
    p_session_id   TEXT,
    p_documents    TEXT[],
    p_expected_seq INTEGER,
    p_writer       TEXT,
    p_wake         BOOLEAN,
    p_dedupe_key   TEXT,
    OUT outcome    TEXT,
    OUT head       INTEGER,
    OUT seq_from   INTEGER,
    OUT seq_to     INTEGER,
    OUT stamped_at TIMESTAMPTZ
) LANGUAGE plpgsql AS $$
DECLARE
    v_leased BOOLEAN;
BEGIN
    SELECT head_seq, COALESCE(lease_owner = p_writer AND lease_until > clock_timestamp(), FALSE)
    INTO head, v_leased
    FROM sessions WHERE id = p_session_id FOR UPDATE;
    IF NOT FOUND THEN
        outcome := 'not_found';
        RETURN;
    END IF;
    IF p_dedupe_key IS NOT NULL THEN
        SELECT first_seq, last_seq INTO seq_from, seq_to
        FROM appends WHERE session_id = p_session_id AND dedupe_key = p_dedupe_key;
        IF FOUND THEN
            outcome := 'repeated';
            RETURN;
        END IF;
    END IF;
    IF p_writer IS NOT NULL AND NOT v_leased THEN
        outcome := 'lease_lost';
        RETURN;
    END IF;
    IF p_expected_seq IS NOT NULL AND p_expected_seq <> head THEN
        outcome := 'conflict';
        RETURN;
    END IF;
    seq_from := head + 1;
    seq_to := head + cardinality(p_documents);
    UPDATE sessions
    SET head_seq = seq_to, updated_at = clock_timestamp(), pending = pending OR p_wake
    WHERE id = p_session_id
    RETURNING updated_at INTO stamped_at;
    INSERT INTO events (session_id, seq, ts, data)
    SELECT p_session_id, head + n, stamped_at, document::jsonb
    FROM unnest(p_documents) WITH ORDINALITY AS incoming (document, n);
    IF p_dedupe_key IS NOT NULL THEN
        INSERT INTO appends (session_id, dedupe_key, first_seq, last_seq)
        VALUES (p_session_id, p_dedupe_key, seq_from, seq_to);
    END IF;
    outcome := 'appended';
END
$$;

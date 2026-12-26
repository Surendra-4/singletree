-- Sessions that are deleted while their files are not yet: a row is added in the transaction that
-- deletes the session and goes when its container, workspace and snapshots are removed.
--
-- This version also stands for a new field in a stored event: `usage` of `model.failed`.
CREATE TABLE deleted_sessions (
    session_id TEXT COLLATE "C" PRIMARY KEY,
    tenant_id  TEXT COLLATE "C" NOT NULL,
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);

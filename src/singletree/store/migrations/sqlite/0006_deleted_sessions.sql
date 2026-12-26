-- Sessions that are deleted while their files are not yet: a row is added in the transaction that
-- deletes the session and goes when its container, workspace and snapshots are removed.
--
-- This version also stands for a new field in a stored event: `usage` of `model.failed`.
CREATE TABLE deleted_sessions (
    session_id TEXT PRIMARY KEY,
    tenant_id  TEXT NOT NULL,
    deleted_at INTEGER NOT NULL
) STRICT, WITHOUT ROWID;

-- Notes that a tenant's sessions keep across sessions. The session a note was saved in is kept
-- as plain text: the note stays when that session is deleted.
--
-- This version also stands for two changes of what is stored as JSON: `memory` among a
-- session's features, and the event `memory.shown`.
CREATE TABLE notes (
    id         TEXT PRIMARY KEY,
    tenant_id  TEXT NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    text       TEXT NOT NULL,
    written_by TEXT NOT NULL,
    session_id TEXT,
    created_at INTEGER NOT NULL
) STRICT, WITHOUT ROWID;

CREATE INDEX notes_by_tenant ON notes (tenant_id, id);

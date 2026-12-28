-- The admin page. A user's email, which the page shows and the command line sets.
ALTER TABLE tenants ADD COLUMN email TEXT;

-- Signing in: a one-time code until it is used or expires, then the session it started until
-- that expires. Of each secret only the SHA-256 is stored. A backup holds neither.
CREATE TABLE admin_codes (
    code_hash  TEXT PRIMARY KEY,
    email      TEXT NOT NULL,
    expires_at INTEGER NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE admin_sessions (
    token_hash TEXT PRIMARY KEY,
    email      TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
) STRICT, WITHOUT ROWID;

-- The page adds up what all tenants used over a range of days, and the primary key of
-- tenant_usage leads with the tenant.
CREATE INDEX tenant_usage_by_day ON tenant_usage (day);

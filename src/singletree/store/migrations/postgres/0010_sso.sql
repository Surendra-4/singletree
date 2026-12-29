-- Signing in through an OpenID Connect provider. A sign-in that has left for the provider, until it
-- comes back or expires, and the session it started in the browser until that expires. Of each
-- secret only the SHA-256 is stored. Whoever loses one of these rows in a crash signs in again,
-- so the tables are UNLOGGED, which also keeps them out of a backup.
CREATE UNLOGGED TABLE signin_states (
    state_hash   TEXT COLLATE "C" PRIMARY KEY,
    browser_hash TEXT NOT NULL,
    nonce        TEXT NOT NULL,
    verifier     TEXT NOT NULL,
    return_to    TEXT NOT NULL,
    expires_at   TIMESTAMPTZ NOT NULL
);

CREATE UNLOGGED TABLE browser_sessions (
    token_hash TEXT COLLATE "C" PRIMARY KEY,
    tenant_id  TEXT NOT NULL REFERENCES tenants (id) ON DELETE CASCADE,
    email      TEXT NOT NULL,
    name       TEXT NOT NULL,
    verified   BOOLEAN NOT NULL,
    created_at TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE INDEX browser_sessions_by_tenant ON browser_sessions (tenant_id);

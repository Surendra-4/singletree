-- What each tenant used on each day, in UTC (YYYY-MM-DD). A row is added to in the transaction
-- that stores the events it counts, and it stays when their session is deleted.
CREATE TABLE tenant_usage (
    tenant_id         TEXT NOT NULL,
    day               TEXT NOT NULL,
    sessions          INTEGER NOT NULL DEFAULT 0,
    runs              INTEGER NOT NULL DEFAULT 0,
    completed         INTEGER NOT NULL DEFAULT 0,
    failed            INTEGER NOT NULL DEFAULT 0,
    cancelled         INTEGER NOT NULL DEFAULT 0,
    stalled           INTEGER NOT NULL DEFAULT 0,
    budget_exhausted  INTEGER NOT NULL DEFAULT 0,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, day)
) STRICT, WITHOUT ROWID;

-- The last day (UTC) a request came with this key. A day, so that it is written once a day.
ALTER TABLE api_keys ADD COLUMN last_used_on TEXT;

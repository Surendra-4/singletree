-- What each tenant used on each day, in UTC. A row is added to in the transaction that stores
-- the events it counts, and it stays when their session is deleted. Writers of one tenant wait
-- for each other here, for as long as one append takes, and only where there is something to
-- count: a new session, the start or end of a run, the end of a model call.
CREATE TABLE tenant_usage (
    tenant_id         TEXT COLLATE "C" NOT NULL,
    day               DATE NOT NULL,
    sessions          BIGINT NOT NULL DEFAULT 0,
    runs              BIGINT NOT NULL DEFAULT 0,
    completed         BIGINT NOT NULL DEFAULT 0,
    failed            BIGINT NOT NULL DEFAULT 0,
    cancelled         BIGINT NOT NULL DEFAULT 0,
    stalled           BIGINT NOT NULL DEFAULT 0,
    budget_exhausted  BIGINT NOT NULL DEFAULT 0,
    prompt_tokens     BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (tenant_id, day)
);

-- The last day (UTC) a request came with this key. A day, so that it is written once a day.
ALTER TABLE api_keys ADD COLUMN last_used_on DATE;

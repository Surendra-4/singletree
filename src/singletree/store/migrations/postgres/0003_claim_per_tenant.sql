-- One claim in one round trip: leases up to p_limit queued sessions to p_worker, longest
-- waiting first, so that no tenant holds more than p_max_leased live leases (NULL: any
-- number). A session over its tenant's cap is passed over, not waited for: it stays queued,
-- and the sessions of other tenants are leased past it.
--
-- The cap is exact however many workers claim at once. A claim counts the leases each tenant
-- holds, and two claims that overlapped would each miss the leases the other was about to
-- take. So a claim with a cap first takes an advisory lock and keeps it until its transaction
-- ends: claims run one after the other. The lock is taken in a statement of its own, and
-- under READ COMMITTED the statement after it sees everything earlier claims committed. The
-- lock is this function's alone and per schema: appends, heartbeats and releases never wait
-- for a claim, and a claim never waits for them. A session whose row an append holds locked
-- is skipped, as it always was, and the next claim takes it.
--
-- `place` is the number of live leases the session's tenant would hold if this session and
-- every one of its sessions that has waited longer were leased.
CREATE FUNCTION claim_sessions(
    p_worker     TEXT,
    p_lease_s    DOUBLE PRECISION,
    p_limit      INTEGER,
    p_max_leased INTEGER
) RETURNS TABLE (session_id TEXT, queued_at TIMESTAMPTZ) LANGUAGE plpgsql AS $$
BEGIN
    IF p_max_leased IS NOT NULL THEN
        PERFORM pg_advisory_xact_lock(1936291945, hashtext(current_schema()));
    END IF;
    RETURN QUERY
    WITH leased AS (
        SELECT tenant_id, count(*) AS leases
        FROM sessions
        WHERE (pending OR lease_owner IS NOT NULL) AND lease_until > clock_timestamp()
        GROUP BY tenant_id
    ), queued AS (
        SELECT s.id,
               row_number() OVER (PARTITION BY s.tenant_id ORDER BY s.updated_at, s.id)
                   + COALESCE(leased.leases, 0) AS place
        FROM sessions AS s LEFT JOIN leased ON leased.tenant_id = s.tenant_id
        WHERE s.pending AND (s.lease_until IS NULL OR s.lease_until <= clock_timestamp())
    ), claimable AS MATERIALIZED (
        SELECT s.id
        FROM sessions AS s JOIN queued ON queued.id = s.id
        WHERE (p_max_leased IS NULL OR queued.place <= p_max_leased)
          AND s.pending AND (s.lease_until IS NULL OR s.lease_until <= clock_timestamp())
        ORDER BY s.updated_at, s.id LIMIT p_limit
        FOR UPDATE OF s SKIP LOCKED
    )
    UPDATE sessions
    SET lease_owner = p_worker,
        lease_until = clock_timestamp() + make_interval(secs => p_lease_s)
    FROM claimable
    WHERE sessions.id = claimable.id
    RETURNING sessions.id, sessions.updated_at;
END
$$;

-- The sessions of a tenant that are queued or leased. Every posted message counts them, and
-- without this index the count read each session the tenant ever had.
CREATE INDEX sessions_active ON sessions (tenant_id) WHERE pending = 1 OR lease_owner IS NOT NULL;

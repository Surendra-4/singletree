-- What `list_family` finds sessions and events by. The forks of a session:
CREATE INDEX sessions_by_parent ON sessions (tenant_id, parent_id) WHERE parent_id IS NOT NULL;

-- A session's messages and the ends of its runs. They are few among its events, and without
-- these the first and the last of them were found only by reading the log. A query must repeat
-- the condition word for word for SQLite to use the index.
CREATE INDEX events_messages ON events (session_id, seq)
    WHERE json_extract(data, '$.type') = 'user.message';
CREATE INDEX events_run_ends ON events (session_id, seq)
    WHERE json_extract(data, '$.type') = 'run.completed';

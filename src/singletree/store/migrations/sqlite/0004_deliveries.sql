-- Where a message was delivered to a run, by the message's id: `list_family` finds the run that
-- answered a message by it. A query must repeat both expressions word for word for SQLite to use
-- the index.
CREATE INDEX events_deliveries ON events (session_id, json_extract(data, '$.message_id'), seq)
    WHERE json_extract(data, '$.type') = 'message.delivered';

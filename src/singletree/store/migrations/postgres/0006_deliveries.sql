-- Where a message was delivered to a run, by the message's id: `list_family` finds the run that
-- answered a message by it. The id is hashed because an imported log can hold one of any length,
-- and PostgreSQL refuses a row whose index entry is over about 2,700 bytes.
CREATE INDEX events_deliveries ON events (session_id, md5(data ->> 'message_id'), seq)
    WHERE data ->> 'type' = 'message.delivered';

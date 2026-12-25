-- A model call that waits for an inference slot has a row of kind 'status' with the text
-- 'queued', so that a stream reader who joins late learns that it waits. `ahead` is how many
-- calls were waiting for the endpoint before it; rows of streamed output leave it null.

ALTER TABLE bus_inflight ADD COLUMN ahead INTEGER;

-- Listing recent runs for the dashboard.
CREATE INDEX runs_recent ON runs (created_at DESC);

-- When each attempt finished, for the task timeline.
ALTER TABLE attempts ADD COLUMN finished_ms bigint;

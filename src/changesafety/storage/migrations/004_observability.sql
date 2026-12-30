-- How long the task waited in READY before this attempt claimed it.
ALTER TABLE attempts ADD COLUMN queued_ms integer;

-- W3C trace context of whoever submitted the run. Observability only.
ALTER TABLE runs ADD COLUMN trace_link text;

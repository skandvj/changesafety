-- Hints that a task became READY, written in the same transaction.
CREATE TABLE outbox (
    event_id     bigserial PRIMARY KEY,
    run_id       text NOT NULL,
    task_id      text NOT NULL,
    kind         text NOT NULL DEFAULT 'task_ready' CHECK (kind IN ('task_ready', 'reconcile')),
    created_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    published_at timestamptz,
    attempts     integer NOT NULL DEFAULT 0,
    FOREIGN KEY (run_id, task_id) REFERENCES tasks
);
CREATE INDEX outbox_pending ON outbox (event_id) WHERE published_at IS NULL;
CREATE INDEX outbox_by_task ON outbox (run_id, task_id, event_id);

-- The stream entry that led to this attempt, acknowledged after the result commits.
ALTER TABLE attempts ADD COLUMN delivery text;

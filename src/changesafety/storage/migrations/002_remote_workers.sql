CREATE TABLE workers (
    worker_id       text PRIMARY KEY,
    name            text NOT NULL,
    secret_hash     text NOT NULL,
    capabilities    text[] NOT NULL,
    max_concurrency integer NOT NULL CHECK (max_concurrency BETWEEN 1 AND 32),
    state           text NOT NULL DEFAULT 'ACTIVE' CHECK (state IN ('ACTIVE', 'DRAINING')),
    registered_at   timestamptz NOT NULL DEFAULT clock_timestamp(),
    last_seen       timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Capability labels a remote worker must hold to receive the task.
ALTER TABLE tasks ADD COLUMN requires text[] NOT NULL DEFAULT '{}';

UPDATE tasks t SET requires = ARRAY(
    SELECT 'executor:' || (spec->>'executor') || '@' || (spec->>'executor_version')
    UNION ALL
    SELECT 'env:' || key || '=' || value FROM json_each_text(spec->'environment')
)
FROM (
    SELECT r.run_id, (e.ord - 1)::integer AS position, e.spec
    FROM runs r JOIN plans p USING (plan_id),
         json_array_elements(p.body->'tasks') WITH ORDINALITY AS e(spec, ord)
    WHERE r.state = 'RUNNING'
) s
WHERE t.run_id = s.run_id AND t.position = s.position;

-- Lets a worker safely resend an acquire request whose reply was lost.
ALTER TABLE attempts ADD COLUMN request_id text;
CREATE UNIQUE INDEX attempts_request ON attempts (worker_id, request_id)
    WHERE request_id IS NOT NULL;

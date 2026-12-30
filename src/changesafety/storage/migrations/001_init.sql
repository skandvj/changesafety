-- Payloads use json, which preserves the text exactly and accepts any escape.
CREATE TABLE plans (
    plan_id    text PRIMARY KEY CHECK (plan_id ~ '^sha256:[0-9a-f]{64}$'),
    body       json NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE runs (
    run_id           text PRIMARY KEY,
    plan_id          text NOT NULL REFERENCES plans,
    submission_key   text NOT NULL UNIQUE,
    request_digest   text NOT NULL,
    state            text NOT NULL DEFAULT 'RUNNING'
        CHECK (state IN ('RUNNING', 'PASSED', 'FAILED', 'INCONCLUSIVE', 'ERROR', 'CANCELED')),
    cancel_requested boolean NOT NULL DEFAULT false,
    summary          json,
    created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at      timestamptz,
    CHECK ((state = 'RUNNING') = (summary IS NULL)),
    CHECK ((state = 'RUNNING') = (finished_at IS NULL))
);

CREATE TABLE tasks (
    run_id        text NOT NULL REFERENCES runs,
    task_id       text NOT NULL,
    position      integer NOT NULL,
    state         text NOT NULL CHECK (state IN (
        'BLOCKED', 'READY', 'LEASED', 'RUNNING', 'RETRY_WAIT', 'SUCCESS', 'TEST_FAILED',
        'INFRA_FAILED', 'TIMED_OUT', 'UNSUPPORTED', 'CANCELED', 'SKIPPED', 'REFUSED')),
    attempts      integer NOT NULL DEFAULT 0,
    max_attempts  integer NOT NULL CHECK (max_attempts >= 1),
    fencing_token bigint NOT NULL DEFAULT 0,
    ready_at      timestamptz NOT NULL DEFAULT clock_timestamp(),
    lease_owner   text,
    lease_until   timestamptz,
    PRIMARY KEY (run_id, task_id),
    UNIQUE (run_id, position),
    CHECK (attempts <= max_attempts),
    CHECK ((state IN ('LEASED', 'RUNNING')) = (lease_owner IS NOT NULL)),
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL))
);

CREATE TABLE task_dependencies (
    run_id          text NOT NULL,
    task_id         text NOT NULL,
    prerequisite_id text NOT NULL,
    PRIMARY KEY (run_id, task_id, prerequisite_id),
    FOREIGN KEY (run_id, task_id) REFERENCES tasks,
    FOREIGN KEY (run_id, prerequisite_id) REFERENCES tasks
);

CREATE TABLE attempts (
    run_id        text NOT NULL,
    task_id       text NOT NULL,
    attempt_no    integer NOT NULL,
    fencing_token bigint NOT NULL,
    worker_id     text NOT NULL,
    started_at    timestamptz NOT NULL DEFAULT clock_timestamp(),
    finished_at   timestamptz,
    outcome       text,
    result_digest text,
    result        json,
    PRIMARY KEY (run_id, task_id, attempt_no),
    UNIQUE (run_id, task_id, fencing_token),
    FOREIGN KEY (run_id, task_id) REFERENCES tasks,
    CHECK ((outcome IS NULL) = (finished_at IS NULL))
);

-- The single accepted terminal result of each task.
CREATE TABLE evidence (
    run_id     text NOT NULL,
    task_id    text NOT NULL,
    attempt_no integer,
    outcome    text NOT NULL,
    record     json NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (run_id, task_id),
    FOREIGN KEY (run_id, task_id) REFERENCES tasks,
    FOREIGN KEY (run_id, task_id, attempt_no) REFERENCES attempts
);

CREATE TABLE audit_events (
    event_id bigserial PRIMARY KEY,
    run_id   text NOT NULL REFERENCES runs,
    task_id  text,
    actor    text NOT NULL,
    event    text NOT NULL,
    detail   text NOT NULL DEFAULT '',
    at       timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE INDEX tasks_ready ON tasks (ready_at, run_id, position) WHERE state = 'READY';
CREATE INDEX tasks_retry ON tasks (ready_at) WHERE state = 'RETRY_WAIT';
CREATE INDEX tasks_leased ON tasks (lease_until) WHERE state IN ('LEASED', 'RUNNING');
CREATE INDEX audit_by_run ON audit_events (run_id, event_id);

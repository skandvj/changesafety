# ADR 0009: Durable coordination on PostgreSQL

**Problem.** Local runs lose progress on a crash and execute serially.

**Decision.** PostgreSQL holds all run state. Workers claim tasks with
`FOR UPDATE SKIP LOCKED`, hold 30-second leases renewed every 10 seconds, and
carry a fencing token. `INFRA_FAILED` and expired leases are retried up to 3
attempts with exponential backoff. Other outcomes are final.

- **Locking.** Multi-task transitions lock the run row, then task rows. Claims
  and heartbeats lock one task. Run locks use `FOR NO KEY UPDATE` so foreign-key
  inserts by claimers don't block.
- **Time.** Expiry uses `clock_timestamp()` after the row lock is held.
- **Replay.** An identical resubmission of an accepted attempt returns
  `duplicate`, even after expiry.
- **Submission.** The server builds plans itself for one configured repository.
  Clients never upload plans.
- **Scope of tables.** Graph snapshots are not stored; the plan records the
  analysis digest.
- **States.** Runs start in `RUNNING` because planning happens beforehand.
- **Access.** psycopg with plain SQL.

**Alternatives.** Locking only task rows everywhere (more parallelism, harder
finalization). SQLAlchemy and Alembic (more machinery). A message broker
(available as an option; see ADR 0011).

**Trade-offs.** Completions within one run are serialized. Local workers talk to
the database directly.

**Failure modes.** A task can execute twice if a worker stalls past its lease;
only one result is accepted. If a worker is killed with SIGKILL, its test
subprocess can outlive it. A single database is a single point of failure.

**Validation.** `tests/integration/` and `benchmarks/results/coordination.txt`.

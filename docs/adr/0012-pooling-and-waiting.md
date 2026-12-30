# ADR 0012: Connection pooling and server-side waiting

**Problem.** Opening a database connection per operation is expensive, and
polling for work delays dispatch.

**Decision.**

- Long-running commands share a `psycopg_pool` pool: up to 10 connections for
  `serve` and 4 for `worker`, adjustable with `--db-pool`. A caller waits at
  most 5 seconds for a connection and then gets the usual "unavailable" error.
  Connections are checked before reuse. Code must never borrow a second
  connection while holding one.
- `LocalDispatch` holds an acquire call for up to 5 seconds. Commits in the
  same process that make work ready, or drain a worker, wake the waiters.
  Waiters also recheck every 2 seconds to notice other processes. At most 48
  calls wait at once, which leaves server threads free for renewals and
  completions. `--no-wait` restores immediate answers.
- No read replicas. Nearly all traffic writes or needs current data.

**Alternatives.** PgBouncer (useful with many coordinators). PostgreSQL
`LISTEN/NOTIFY` (wakes across processes, needs a dedicated connection).

**Trade-offs.** Waking every waiter causes a few extra queries per event.
`PgStore` used directly from Python stays unpooled unless asked.

**Evidence.** `benchmarks/results/pool.txt`.

**Validation.** `tests/integration/test_pool.py`.

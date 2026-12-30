# ADR 0011: Optional Redis Streams delivery

**Problem.** If idle workers poll PostgreSQL, slow polling delays dispatch and
fast polling loads the database.

**Decision.** Offer Redis Streams as an opt-in experiment, off by default.

- **Server side.** The coordinator publishes and consumes the stream. Workers
  keep the same gRPC protocol and simply let an acquire call wait. This keeps
  Redis credentials off worker machines, keeps one place that enforces leases,
  and lets fallback happen without worker changes.
- **Outbox.** A hint row is inserted in the transaction that makes a task
  READY. A publisher sends committed rows and then marks them, so a crash in
  between duplicates hints.
- **Hints only.** Every hint leads to a normal fenced claim in PostgreSQL.
- **Acknowledgement.** An entry is acknowledged and deleted after its outcome
  commits, or once the database shows it is stale. Entries idle for one lease
  are reclaimed with `XAUTOCLAIM`.
- **Bounds.** Publishing is tried 5 times and an entry is delivered at most 5
  times. A reconciler re-announces READY tasks after 10 seconds, doubling up to
  5 minutes. Published outbox rows for finished tasks last one day.
- **Outage.** On any Redis error the coordinator polls PostgreSQL for 2 seconds
  and reports `degraded`.
- **Durability.** None required. Redis may run without persistence.

**Alternatives.** Faster polling. An in-process wake-up. PostgreSQL
`LISTEN/NOTIFY`.

**Evidence.** See `docs/benchmark-method.md`. Redis cut median dispatch lag
from 243 ms to 17 ms against 500 ms polling and reduced idle database
traffic. A simple in-process wake-up matched that latency and had higher
throughput. That wake-up is the default (ADR 0012) and Redis stays off.
It would earn its place with
several coordinators or other consumers of the same events.

**Trade-offs.** A second system to run, extra writes per task, and one server
thread per waiting acquire.

**Failure modes.** A lost hint delays a task until reconciliation. With mixed
worker capabilities, hints are passed along and that worker falls back to the
database. The 100,000-entry cap can trim old entries; reconciliation repairs it.

**Validation.** `tests/integration/test_streams.py`, `benchmarks/results/delivery.txt`.

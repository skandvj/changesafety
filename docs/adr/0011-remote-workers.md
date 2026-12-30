# ADR 0011: Remote workers over gRPC

**Problem.** R2 workers needed database credentials, the repository, the
approval file, and a shared artifact directory.

**Decision.** Workers speak the versioned `changesafety.worker.v1` gRPC
service. Only the coordinator touches PostgreSQL, Git, approval, and storage.

- **Identity.** A shared enrollment token, distinct from the API token, buys a
  per-worker session token. Its hash is stored in `workers`, so sessions
  survive a coordinator restart. The caller's identity always comes from that
  token.
- **Transport.** Plaintext is allowed only on loopback. Any other address
  requires TLS.
- **Ambiguous replies.** Every call after registration is safe to repeat. Acquire
  carries a request ID stored on the attempt. Only `UNAVAILABLE`,
  `DEADLINE_EXCEEDED`, and `ABORTED` are retried, with jittered backoff for up
  to 60 seconds. The server refuses calls without a deadline.
- **Scheduling.** Each task stores required labels (`executor:name@version`,
  `env:key=value`). `PgStore` gained `claim_for`, which locks the worker row
  and then one task, enforcing labels, drain state, and the concurrency limit
  atomically. Existing methods behave as before.
- **Results.** The coordinator builds the stored record from its own plan, so a
  worker cannot alter identity, revision, or requiredness. A SUCCESS must be
  backed by passing cases, and for pytest the coordinator recomputes it from
  the uploaded events.
- **Source.** A deterministic bundle (JSON index plus raw bytes) named by
  SHA-256. The worker checks that digest, each Git object ID, and every path.
  Bundles are cached in memory and never written to disk on the server.
- **Artifacts.** Streamed to a temporary file, verified, then hard-linked into
  place once. Invalid evidence turns the attempt into INFRA_FAILED. Files of
  finished attempts that back no evidence are deleted after an hour.
- **Drain.** SIGTERM or `POST /v1/workers/{id}/drain` stops new work. Running
  tasks get 300 seconds by default, then are stopped and reported as
  INFRA_FAILED so another worker retries them.
- **Reaping.** A coordinator thread recovers expired leases.

**Alternatives.** REST for workers (gRPC gives a typed, versioned contract and streaming). Mutual TLS
(better identity, more setup). Tar archives for source (more parsing hazards).
Object storage for artifacts (unneeded at this size).

**Trade-offs.** Workers poll. Each RPC makes several short database
connections. Whole source trees are held in memory.

**Failure modes.** A task no worker can run waits indefinitely. An outage
longer than a lease stops running tests and consumes an attempt. A dishonest
worker can still fabricate consistent evidence.

**Validation.** `tests/integration/test_remote.py` and
`benchmarks/results/r3a.txt`.

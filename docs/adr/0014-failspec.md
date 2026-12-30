# ADR 0014: FailSpec resilience executor

**Problem.** Unit tests rarely show how a service behaves when a dependency
fails.

**Decision.** `failspec` is one more executor in the existing planner and
scheduler.

- **Binding.** Check arguments are `[contract path, sha256 of the file]`, so
  approving a check approves the exact contract. Editing the contract without
  updating the manifest is refused; updating both needs reapproval.
- **Closed vocabulary.** Fixtures, dependency aliases, routes, observable
  fields, invariants, and fault types are fixed in `failspec/contract.py`.
  Every number is bounded.
- **Isolation.** Each repetition gets fresh containers. The application and
  its two Redis dependencies sit on an internal network. Only Toxiproxy is
  reachable from the host, on 127.0.0.1. Containers run unprivileged with
  resource limits and digest-pinned images. Source is piped in; nothing is
  mounted.
- **Faults.** `latency`, `unavailable`, and `timeout` through Toxiproxy. The
  timeout fault lets commands through and withholds replies.
- **Judgement.** All repetitions run and are recorded. A pure `judge` function
  turns observations into an outcome, and the coordinator reruns it.
- **Retries.** Failures before the first fault may be retried. After that the
  result is final, so a rerun cannot hide a breach.
- **Cleanup.** A failed teardown quarantines the fixture and blocks further
  experiments on that machine until `changesafety failspec release`.

**Alternatives.** Testcontainers (an extra dependency over a few CLI calls).
A separate approval list for fixtures (redundant with per-check approval).
Keeping contracts in the manifest (a manifest schema change).

**Trade-offs.** One built-in fixture with a fixed HTTP interface. Both
dependencies are Redis. Requests are sequential. The application container can
reach Toxiproxy's control port inside the network, so this suits trusted code
only; the executor confirms the fault is still active after the workload.

**Not covered here.** Worker interruption tests
ChangeSafety itself and is covered by the W1 tests.

**Validation.** `tests/unit/test_failspec.py`, `tests/e2e/test_failspec_docker.py`.

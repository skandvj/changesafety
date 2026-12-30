# ADR 0008: Local execution and pytest evidence

**Problem.** Exit code 0 does not show that the required tests ran.

**Decision.** `TestExecutor` combines static validation, execution, and
normalization. Each task gets a fresh checkout written from Git blobs and runs
in its own process group with a minimal environment. A recorder plugin inside
pytest logs per-test events. pytest is pinned to 9.2.0.

**Deviation.** pytest exits 2 both on interruption and on collection errors.
With recorded collection errors this is `TEST_FAILED`; otherwise `CANCELED`.

**Alternatives.** JUnit XML alone (loses xpass and per-phase detail).
`git worktree` (runs filters and hooks). Containers (more isolation, more
machinery; deferred).

**Trade-offs.** Tests share the interpreter that runs ChangeSafety. Third-party
pytest plugins are not autoloaded. In local mode tasks run one at a time with no retries.

**Failure modes.** Test code can forge recorder output, escape the process
group with `setsid`, or read the approval file. Hence trusted code only.

**Validation.** `tests/e2e/test_pytest_executor.py` uses real subprocesses.

## Incremental graph deferred

Building a 3,000-module graph took about 0.2 s of a 1.5 s analysis
(`benchmarks/results/bench.json`), so caching parsed imports was not justified.

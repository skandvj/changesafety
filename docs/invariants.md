# Invariants

| # | Invariant | Status |
|---|---|---|
| 1 | At most one accepted result per task | Enforced by primary key |
| 2 | Stale tokens rejected | Enforced |
| 3 | No task before its prerequisites | Enforced |
| 4 | Unverified required checks never PASS | Enforced |
| 5 | Committed transitions survive restart | Enforced |
| 6 | Evidence matches provenance | Coordinator fills provenance and verifies digests |
| 7 | No duplicate accepted results | Enforced for resubmitted results |
| 8 | Failures not retried away | Only infrastructure failures retry |
| 9 | Unknown coverage visible and conservative | Enforced |
| 10 | No production targets | Not enforceable for executed tests; see threat model |

## Specific guarantees

1. Identical inputs produce identical reports and plan IDs.
2. Analysis ignores the working tree and never executes source, unless
   `--worktree` asks for a local snapshot of uncommitted files.
3. Every node reachable backward through either graph is reported.
4. A report with any gap has coverage `UNKNOWN`.
5. Removing a dependency in head cannot hide impact visible in base.
6. Nothing runs without a matching approval and a trusted head.
7. A changed approval invalidates existing plans.
8. An unapproved weakening of a required check yields FAIL.
9. Shadow mode always includes the full suite or blocks PASS.
10. A run is final only when every task has accepted evidence.
11. One idempotency key maps to one run.
12. A remote worker can act only on attempts leased to it.
13. Stored artifacts are never overwritten.
14. A draining worker receives no new leases.
15. Losing, duplicating, or forging Redis hints cannot change accepted results.
16. A FailSpec result measured under fault is never retried automatically.
17. Each repetition uses a new fixture, and failed cleanup blocks new ones.
18. Enabling telemetry, or a failing telemetry backend, cannot change a verdict.
19. The dashboard only reads. It shows stored verdicts and never computes one.
20. A pytest task cannot succeed if its process loaded a module defined under
    the source roots from outside the checkout.
21. Recorded usage is advisory. Its predictions and its internal errors cannot
    change a plan, the checks that run, or a verdict.
22. Shadow test selection cannot skip tests. Selected test selection may skip
    unselected tests. A missing recording or a selector error runs every test.

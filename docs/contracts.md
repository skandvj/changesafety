# Contracts

## Analyzer (`analysis/analyzers.py`)

`ArtifactAnalyzer`: `name`, `version`, `languages`, `select(ctx)`,
`analyze(ctx, blobs) -> Snapshot`. Output must be deterministic, nodes must be
tracked paths, and edges must join the analyzer's own nodes. Cross-analyzer
edges are declared in the manifest.

## Executor (`executors/contract.py`)

- `ExecutorSpec.validate(args, environment)`, `implicit_inputs(args)`, and
  `source_roots(analyzers)` are used at plan time. Each planned task records
  its `source_roots`.
- `TestExecutor.execute(spec, workdir, outdir) -> ExecutionResult`.
- `TaskSpec.record_usage` asks for an advisory `usage.json` artifact.
  Executors may ignore it.
- `TaskSpec.record_selector` asks for a `sel.json.gz` recording used by
  [test selection](test-selection.md). Executors may ignore it.
- Return `SUCCESS` only with positive evidence. Raised exceptions become
  `INFRA_FAILED`.

## Records

| Schema | Identity | Contents |
|---|---|---|
| `changesafety.analysis/v1` | `report_digest` | Facts about a change |
| `changesafety.plan/v1` | `plan_id` | Ordered tasks, violations, gaps |
| `changesafety.run/v1` | random `run_id` | Attempts, evidence, verdict, flags |
| `changesafety.usage/v1` | inside a run record | Experimental [usage prediction](usage-recording.md#json-output) |

## Approval file (version 1)

Generate a draft with `changesafety approval-template`.

```terminal
$ changesafety approval-template --repo /path/to/repo > /tmp/approval.yaml
$ head -n 12 /tmp/approval.yaml
version: 1
policy_version: draft-1
root_commits:
- 0b532a7962b615212117f1222d38232adcdf81a3
trust: attested
mode: shadow
test_selection: shadow
checks:
  alerts-unit: sha256:3d921f0c5844a725a1e73dee35b07d3da495e5bca97fc28497586c89788e048a
  irrigation-integration: sha256:dafff780cdc910bf1aba88156f3f6bd08320f26ad34af7023abee83e657e42a4
```

Review that file before you use it. Keep it outside the repository.

| Key | Meaning |
|---|---|
| `policy_version`, `root_commits`, `checks` | Required identity and approved digests |
| `trust` | `attested` (`verify` needs `--trust-head`; `check` uses the head commit unless you pass `--trust-head`) or `protected_ref` |
| `mode` | `shadow` (default) or `selected`. This chooses checks, not tests |
| `test_selection` | `shadow` (default) or `selected`. See [test selection](test-selection.md) |
| `full_suite` | Approved digest |
| `retirements` | `{check, definition, replacement?}` |
| `retired_components`, `scope_changes` | Accepted removals and scope edits |
| `fallback_coverage` | Component -> checks whose evidence covers it |
| `ignored_docs`, `no_checks` | Approved docs patterns; `allow_no_diff`, `allow_docs_only` |
| `allowed_skips` | Check -> test IDs allowed to skip |
| `max_timeout_seconds` | Cap per task (default 3600) |

The `binding` value printed with each violation is what an approval cites.

## Outcomes

| Outcome | pytest | Required-task verdict |
|---|---|---|
| SUCCESS | 0 with complete passing evidence | PASS |
| TEST_FAILED | 1, or 2 with collection errors | FAIL |
| CANCELED | 2 | INCONCLUSIVE |
| INFRA_FAILED | 3, 4, 6, other | ERROR |
| TIMED_OUT | deadline | ERROR |
| UNSUPPORTED | 5, skips, xfail, xpass, missing evidence, code imported from outside the checkout | INCONCLUSIVE |
| SKIPPED, REFUSED | not run | INCONCLUSIVE |

Precedence: FAIL, ERROR, INCONCLUSIVE, PASS. Optional tasks only add flags.

## pytest arguments

Relative paths with optional `::selector`, plus `-x`, `--strict-markers`,
`--strict-config`. Environment keys: `python` (e.g. `"3.13"`), `platform`.

## pytest import path

The head commit's Python source roots go first on the import path of the
pytest process, so `pythonpath` in pytest's configuration is optional. The
recorder logs an `imports` event in `events.jsonl` with those roots and every
module that the roots define but that was loaded from outside the checkout.
Any such module turns a passing result into UNSUPPORTED. A failing result
stays TEST_FAILED and names the module. Success requires an `imports` event
whose roots match the plan.

Child processes started by tests do not inherit this path and are not checked.

## Recorded usage

With `verify --record-usage`, the run record has an extra `usage` field and
the full suite has a `usage.json` artifact. Both are experimental and are
described in the [recorded usage guide](usage-recording.md#json-output).

## Coordinator API

All `/v1` routes need `Authorization: Bearer $CHANGESAFETY_API_TOKEN`.

| Route | Purpose |
|---|---|
| `GET /healthz` | Liveness |
| `POST /v1/plans` | `{base, head, compare?}` |
| `GET /v1/plans/{id}` | Stored plan |
| `POST /v1/runs` | `{plan_id, trust_head?}` with `Idempotency-Key` header |
| `GET /v1/runs?limit=N` | Newest runs first, 1 to 200, default 50 |
| `GET /v1/runs/{id}/view` | Dashboard view (`changesafety.view/v1`) |
| `GET /v1/runs/{id}` | Run record plus `run_state`, `task_states`, `attempts`, `events` |
| `GET /v1/runs/{id}/summary` | Run summary (`changesafety.summary/v1`) |
| `POST /v1/runs/{id}/cancel` | Cancel pending work and signal running tasks |
| `GET /v1/runs/{id}/junit` | JUnit XML of a finished run |
| `GET /v1/metrics` | Counts by state, plus `db_pool` and `dispatch` (Redis) sections when enabled |
| `GET /v1/runs/{id}/artifacts/{path}` | Stored artifact of a run |
| `GET /v1/workers` | Registered remote workers |
| `POST /v1/workers/{id}/drain` | Stop giving a worker new tasks |

Errors: 400 invalid, 401 unauthorized, 404 unknown, 409 conflict or stale plan,
422 malformed body, 503 database unavailable.

Worker protocol (`PgStore`): `claim`, `heartbeat` -> ok/cancel/lost,
`complete` -> accepted/duplicate/rejected, `reap`.

## Remote workers

Schema: `src/changesafety/remote/worker.proto`. Regenerate bindings with
`scripts/gen_proto.sh`.

| RPC | Returns |
|---|---|
| `RegisterWorker` | Worker ID, session token, timing, limits |
| `AcquireTask(request_id)` | ASSIGNED with lease, task, source digest; NO_WORK; DRAINING |
| `RenewLease` | OK, CANCEL, or LOST, plus drain flag |
| `FetchSource` | Stream of source bundle chunks |
| `UploadArtifact` | The stored artifact reference |
| `CompleteAttempt` | ACCEPTED, DUPLICATE, or REJECTED |
| `DrainWorker` | Number of leases still held |

Credentials travel as `authorization: Bearer <token>` metadata.

| Status | Meaning | Retried |
|---|---|---|
| UNAVAILABLE, DEADLINE_EXCEEDED, ABORTED | Outcome unknown | Yes |
| UNAUTHENTICATED | Bad credentials | No |
| PERMISSION_DENIED | Attempt belongs to someone else | No |
| FAILED_PRECONDITION | Lease no longer held | No |
| INVALID_ARGUMENT | Malformed request, bad digest, no deadline | No |
| ALREADY_EXISTS | Different content under the same artifact name | No |

`AcquireTask` can wait up to 5 seconds for work (`wait_ms`).
`RegisterReply.acquire_wait_ms` advertises that limit. `--no-wait` on the
server turns waiting off.

Limits: 16 MiB per message, 50 MB per artifact, 8 artifacts and 100 MB per
attempt, 32 concurrent tasks per worker, 600 s maximum deadline.

## Optional Redis delivery

Enable with `serve --grpc ... --redis` and `CHANGESAFETY_REDIS_URL`.

- Stream `changesafety:ready`, consumer group `workers`, one consumer per
  worker ID. Entries hold only `run` and `task`, plus `traceparent` when
  telemetry is on.
- The `dispatch` section of `/v1/metrics` has `degraded`, `outbox_backlog`,
  and counters such as `published`, `delivered`, `stale`, `reclaimed`, and
  `fallback_polls`.

## FailSpec

Check: `executor: failspec`, `args: [path.yaml, "sha256:..."]`. Get the digest
with `changesafety failspec check FILE`. Examples are in
`examples/resilience_repo/contracts/`.

The `greenhouse-service` fixture starts `src/greenhouse/service.py` on port
8000 with `CACHE_ADDR` and `STORE_ADDR`. The application serves `GET /health`,
`GET /moisture` (returns `moisture`, `source`), and `POST /waterings` with
`{"key": ...}` (returns `recorded`, appends the key to the store list
`waterings`).

| Situation | Outcome | Verdict |
|---|---|---|
| Enough repetitions passed | SUCCESS | PASS |
| Too many repetitions breached | TEST_FAILED | FAIL |
| Baseline not met, invalid contract | UNSUPPORTED | INCONCLUSIVE |
| Contract digest mismatch | REFUSED | INCONCLUSIVE |
| Docker or Toxiproxy failure | INFRA_FAILED | ERROR |
| Task deadline | TIMED_OUT | ERROR |
| Cleanup failure | INFRA_FAILED, or TEST_FAILED if already breached | ERROR flag `cleanup_failed` |

Evidence is `failspec.json`: the contract, environment, every response, phase
timings, and the verdict.

## Observability

- `changesafety.summary/v1` holds `run_id`, `plan_id`, `state`, `verdict`,
  `elapsed_ms`, `progress`, `queue_ms`, `execution_ms`, `attempts`, `retries`,
  `expired_leases`, `rejected_completions`, `coverage`, `faults`, `tasks`,
  `flags`, and `trace_id`. `verdict` is null until the run ends. `queue_ms` is
  null for local runs.
- Trace context is a W3C `traceparent`: an HTTP request header, field 7 of the
  gRPC `Assignment`, gRPC call metadata, and a Redis entry field.
- The trace ID is the first 16 bytes of SHA-256 over `trace:RUN_ID`.
- Metric names and labels are listed in the [observability guide](observability.md).

`changesafety.view/v1` holds the stored `verdict`, `state`, and `flags`, the
plan's `explanations`, `gaps`, `violations`, and `blockers`, and each task's
state, reasons, cases, artifacts, and attempts with `queued_ms`, `start_ms`,
and `duration_ms`. It also holds `cancel_requested` and `fallback_gaps`. Each
explanation's `path` lists hops with `cause`, `node`, `kind`, `relation`, and
`text`, the same wording the CLI prints.

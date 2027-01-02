# Observability

There are three ways to see what ChangeSafety is doing.

| You want to | Use | Setup |
|---|---|---|
| See how one run went | `changesafety summary` | None |
| Search events across runs | JSON logs | One flag |
| Follow a run across processes, chart trends, alert | Traces and metrics | A file or an OpenTelemetry backend |

Telemetry is off by default. ChangeSafety sends data only to the destination
you configure.

## Run summary

```sh
changesafety summary RUN_ID --repo REPO
changesafety summary RUN_ID --coordinator http://127.0.0.1:8765 --wait 600
```

A local summary looks like this:

```terminal
$ changesafety summary run-4939c8310b7546e1abc9902ca2cf4540 --repo /path/to/repo
Run run-4939c8310b7546e1abc9902ca2cf4540
State: FINISHED   Verdict: PASS   Elapsed: 1127 ms
Progress: 5/5 tasks (SUCCESS 5)
Execution: p50 210 ms, max 217 ms, total 1025 ms
Attempts: 5   Retries: 0   Expired leases: 0   Rejected results: 0
Coverage gaps: 0   Policy violations: 0

  SUCCESS       irrigation-unit 210 ms
  SUCCESS       irrigation-integration 189 ms
  SUCCESS       schedule-unit 193 ms
  SUCCESS       soil-unit 216 ms
  SUCCESS       @full-suite 217 ms
```

The second form reads `CHANGESAFETY_API_TOKEN` and prints progress while it
waits. The summary shows progress, queue wait, execution time, retries,
expired leases, rejected results, coverage gaps, and failed fault experiments.
`--format json` gives the same data for scripts. The exit code matches the
verdict, or is 2 while the run is unfinished.

The summary is built from stored records, so it works with telemetry off.

## Try traces

```sh
python examples/remote_demo.py --telemetry
```

This runs the remote worker demo and prints a timeline of the run, including
the attempt that died and the retry that replaced it.

## Turning telemetry on

A contributor source install already includes these packages. A PyPI install
needs the extras: `pip install 'changesafety[server,telemetry]'`.

Pass `--telemetry TARGET` to `analyze`, `plan`, `verify`, `serve`, `worker`,
or `remote-worker`, or set `CHANGESAFETY_TELEMETRY`. Enable it on the
coordinator and on every worker.

| Target | Destination |
|---|---|
| `off` | Nothing (default) |
| `file:PATH` | Append JSON lines to a local file |
| `otlp:http://HOST:4318` | An OTLP/HTTP receiver |
| `otlp` | The receiver named by `OTEL_EXPORTER_OTLP_ENDPOINT` |

### A local file

```sh
changesafety verify ... --telemetry file:/tmp/trace.jsonl
jq -c 'select(.type == "span") | {name, duration_ms, attributes}' /tmp/trace.jsonl
```

Several processes can append to one file. New files are readable only by
their owner. The file is never rotated.

### Viewing traces in Jaeger

```sh
docker run --rm -p 127.0.0.1:4318:4318 -p 127.0.0.1:16686:16686 jaegertracing/jaeger:2.23.0
python examples/remote_demo.py --telemetry otlp:http://127.0.0.1:4318
```

Open http://127.0.0.1:16686 and search for the trace ID printed by the
summary. Jaeger shows traces only.

### Metrics in Prometheus

Start Prometheus 3 with `--web.enable-otlp-receiver` and use
`--telemetry otlp:http://127.0.0.1:9090/api/v1/otlp`. Prometheus renames
`changesafety.runs` to `changesafety_runs_total` and
`changesafety.dispatch.lag` to `changesafety_dispatch_lag_seconds`.

### Your own backend

To keep both traces and metrics, point ChangeSafety at an OpenTelemetry
Collector or any service that accepts OTLP over HTTP. For a hosted service:

```sh
export CHANGESAFETY_TELEMETRY=otlp
export OTEL_EXPORTER_OTLP_ENDPOINT=https://otlp.example.com
export OTEL_EXPORTER_OTLP_HEADERS="authorization=Bearer%20TOKEN"
```

Credentials in the URL are refused. `OTEL_SERVICE_NAME` and
`OTEL_RESOURCE_ATTRIBUTES` override the defaults. To keep a tenth of runs, set
`OTEL_TRACES_SAMPLER=traceidratio` and `OTEL_TRACES_SAMPLER_ARG=0.1` on every
process.

## Traces

Each run is one trace.

```text
run
├─ queue.wait
├─ dispatch.publish → dispatch.consume      (Redis only)
├─ attempt
│  ├─ source.prepare
│  └─ worker.attempt
│     ├─ source.fetch → rpc.fetch_source
│     ├─ checkout
│     ├─ execute → failspec.repetition → failspec.before, during, after
│     ├─ artifact.upload → rpc.upload_artifact
│     └─ complete → rpc.complete → artifacts.verify
└─ policy.evaluate
```

Local runs have `analyze`, `plan.build`, and `attempt` directly under `run`.

- A retried attempt links to the attempt before it.
- `run.submit` and `run` link to each other. Send a W3C `traceparent` header
  to connect them to your own trace. GET requests are traced only with that
  header.
- The `run` span is written when the run finishes.
- Infrastructure failures, timeouts, expired leases, and ERROR runs are marked
  as errors. A failing test is a normal result.

## Metrics

All names start with `changesafety.`. Durations are in seconds.

| Metric | Type | Labels | Meaning |
|---|---|---|---|
| `runs` | counter | `state` | Finished runs: PASSED, FAILED, INCONCLUSIVE, ERROR, CANCELED |
| `attempts` | counter | `outcome`, `executor` | Finished attempts |
| `retries` | counter | `reason` | Retries after `infra` failure or an `expired` lease |
| `lease_expirations` | counter | | Leases that ran out |
| `rejected_completions` | counter | `reason` | `stale` or `conflict` results |
| `coverage_gaps` | counter | `kind` | Uncovered gaps in finished runs |
| `fault_assertions` | counter | `assertion`, `result` | FailSpec assertion results |
| `dispatch_events` | counter | `event` | Redis delivery events |
| `graph_build.duration` | histogram | `side` | Building one dependency graph |
| `plan.duration` | histogram | | Analysis and planning |
| `dispatch.lag` | histogram | | From ready to leased |
| `execution.duration` | histogram | `executor` | Running one check |
| `run.duration` | histogram | `state` | Whole run |
| `recovery.delay` | histogram | | From lease expiry to recovery |
| `artifact_upload.duration` | histogram | | Uploading one artifact |
| `tasks` | gauge | `state` | READY, RETRY_WAIT, and LEASED tasks |
| `oldest_ready.age` | gauge | | Wait of the oldest ready task |
| `worker.capacity` | gauge | | Slots on recently seen remote workers |
| `outbox.backlog` | gauge | | Unpublished Redis hints |

`serve` samples gauges every 10 seconds. Labels never contain run, task, or
worker IDs.

Useful alerts: `oldest_ready.age` staying high, `lease_expirations` rising,
and a growing share of `runs` in ERROR.

## JSON logs

Add `--log-format json` to `serve`, `worker`, or `remote-worker`, or set
`CHANGESAFETY_LOG_FORMAT=json`. Logs go to standard error, one object per line.

```json
{"time": "2026-12-29T12:00:00.000+00:00", "level": "info", "service": "changesafety-coordinator", "event": "attempt_finished", "run_id": "run-...", "task_id": "soil-unit", "attempt": 1, "worker_id": "...", "outcome": "SUCCESS"}
```

Events include `run_created`, `task_leased`, `attempt_finished`,
`retry_scheduled`, `completion_rejected`, `run_finished`, and
`attempt_reported`. With telemetry on, lines also carry `trace_id` and
`span_id`. Warnings include only the error type. Switch to text logs when you
need the full message.

## Privacy

Traces, metrics, and JSON logs leave out source code, file paths, check
arguments, test output, failure reasons, error messages, and tokens. They do
include task IDs, which come from the check names in `changesafety.yaml`.

## Reliability and cost

If the backend is down, runs continue and verdicts stay the same. One warning
is printed, excess spans are dropped, and exiting can take up to 5 seconds
longer. Use stored evidence for audits, because telemetry can lose data.

In a synthetic benchmark, a span cost about 16 µs and throughput of empty
tasks fell about 6%. See [benchmarks](benchmark-method.md#telemetry-overhead).

## CI

`python examples/ci_verdicts.py OUTPUT_DIR` produces every verdict and checks
its exit code. A pipeline can react to each one:

```sh
code=0
changesafety verify --repo . --local --plan "$PLAN" --approval "$APPROVAL" \
  --trust-head "$SHA" --telemetry "file:$PWD/trace.jsonl" || code=$?
case $code in
  0) echo "passed" ;;
  1) echo "the change broke something" ;;
  2) echo "not enough evidence; needs review" ;;
  3) echo "infrastructure problem; retry the job" ;;
  *) echo "bad configuration" ;;
esac
exit "$code"
```

Keep the approval file outside the change under review, and upload the run
directory and trace file as build artifacts.

This repository's CI reads `.github/changesafety-approval.yaml` from the base
commit, then runs `changesafety check` in shadow. Shadow still runs every
test. If the base commit has no manifest yet, CI runs pytest instead.
CI restores the `main` recording cache when a pull request cache is missing,
and saves the state directory even if the check fails. Cache keys keep the
GitHub commit SHA.

Check runs committed files only, so the dashboard build is not present and
those tests skip inside check. The approval file allows those skips. CI still
runs the dashboard tests after the dashboard is built.

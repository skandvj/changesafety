# ADR 0015: Observability

**Problem.** A run can cross an API request, a queue, several worker
processes, and retries. Operators need to see where time went and why work
was repeated, without letting that machinery affect results.

**Decision.**

- The code calls a small standard-library facade in `telemetry/`. It does
  nothing until a backend is installed. The OpenTelemetry backend lives in an
  optional `telemetry` extra and uses its own providers, so nothing is
  exported unless the operator asks. FastAPI's built-in telemetry is off.
- Every backend call is guarded. Export happens in background threads with a
  bounded queue, and shutdown waits at most 5 seconds.
- A run's trace ID and the span IDs of its root and attempts are derived from
  the run ID, task position, and attempt number. The coordinator records the
  `run` and `attempt` spans after the matching transaction commits, using
  timestamps from the database. Workers attach their spans underneath.
- Each attempt has its own span. A retry links to the previous attempt. The
  submitting request and the run link to each other, and the request's context
  is stored in `runs.trace_link`.
- Context travels as a W3C `traceparent` in HTTP headers, the gRPC
  assignment, gRPC metadata, and Redis entries. Context received from a worker
  or from Redis is followed only if it belongs to the same run's trace.
- Metric names, labels, and label values come from a fixed catalog. Unknown
  values become `other`.
- Spans carry identifiers, counts, and fixed vocabularies. JSON logs drop
  free-form arguments and tracebacks.
- The run summary is computed from stored evidence and database timestamps, so
  it works with telemetry off. `attempts.queued_ms` records queue wait.

**Alternatives.** Storing trace context for every task (more state to keep in
step). Making the run a child of the HTTP request (a run outlives its request
and may be resubmitted). Using the global OpenTelemetry API directly (adds a
core dependency and exposes us to whatever else configures it).

**Trade-offs.** The root span appears only when the run ends. A crash between
commit and export loses those spans and counts, so telemetry is not an audit
record. Unauthenticated POST requests to `/v1` create spans. Sampling by trace
ID keeps or drops whole runs.

**Evidence.** `benchmarks/results/telemetry.txt`.

**Validation.** `tests/e2e/test_telemetry.py`,
`tests/integration/test_observability.py`.

# Benchmarks

All workloads are **synthetic**. Raw data: `benchmarks/results/bench.json`.
Reproduce with `python -m benchmarks.run`.

Environment: Apple M3 Pro (11 cores), macOS 26.5, Python 3.13.9, Git 2.51.2.

## Timing

Random DAG, seed 0, three imports per module, 20 packages. The root module
changes, so every module is affected. One warm-up, then the median of 5 runs
(3 for end-to-end).

| Modules | Edges | Build | Traversal | Full analysis | Plan only |
|---|---|---|---|---|---|
| 200 | 1,394 | 12 ms | 0.5 ms | 194 ms | 10 ms |
| 1,000 | 6,994 | 65 ms | 3.1 ms | 541 ms | 49 ms |
| 3,000 | 20,994 | 207 ms | 11 ms | 1,544 ms | 160 ms |

<figure class="chart-card">
  <figcaption>ChangeSafety full analysis · synthetic DAG</figcaption>
  <div class="cmp">
    <div class="cmp-line cs"><span>200 modules</span><b style="--w:12.6%"></b><em>194 ms</em></div>
    <div class="cmp-line cs"><span>1,000 modules</span><b style="--w:35%"></b><em>541 ms</em></div>
    <div class="cmp-line cs"><span>3,000 modules</span><b style="--w:100%"></b><em>1,544 ms</em></div>
  </div>
</figure>

Three rebuilds per size gave one plan ID. Peak RSS of the whole benchmark
process was 199 MB.

## Fixtures and selectivity

13 of 13 polyglot scenarios matched their expectations.

Ten components with one check each:

| Topology | Selected | Expected | Missed | Gaps |
|---|---|---|---|---|
| sparse | 2/10 | 2 | 0 | 0 |
| diamond | 4/10 | 4 | 0 | 0 |
| dense | 10/10 | 10 | 0 | 0 |
| test only | 1/10 | 1 | 0 | 0 |
| shared config | 10/10 | 10 | 0 | 0 |
| unknown import | 1/10 | 1 | 0 | 1 |
| hidden runtime link | 1/10 | 2 | 1 | 0 |

No topology over-selected. The last row is deliberately constructed: an
undeclared runtime dependency is missed without any gap.

## Execution

One greenhouse shadow run: 4 of 9 checks selected plus the full suite,
756 ms total, 126-193 ms per task.

<figure class="chart-card">
  <figcaption>Greenhouse checks · one soil.py change</figcaption>
  <div class="legend">
    <span><i class="swatch full"></i>Typical CI · every check</span>
    <span><i class="swatch cs"></i>ChangeSafety selected</span>
  </div>
  <div class="stack">
    <div class="stack-row">
      <strong>This change</strong>
      <div class="stack-track"><i style="--w:44.4%"></i></div>
      <em>4 / 9</em>
      <span>5 skipped</span>
    </div>
  </div>
</figure>

## Limitations

Tiny files, one machine, few repetitions, no tail percentiles. Expectations
were written by the project's authors. None of this predicts behavior on real code.

## Coordination

`python -m benchmarks.coordination`, raw output in `benchmarks/results/coordination.txt`.
PostgreSQL 14.19 with `fsync=off`, 240 no-op tasks, one trial per setting,
measured without connection pooling.

| Worker threads | Tasks/s |
|---|---|
| 1 | 155 |
| 2 | 265 |
| 4 | 387 |
| 8 | 385 |

With 100,000 task rows, claim and expiry queries used their partial indexes
and ran in under 0.1 ms. Disabling fsync flatters these numbers.

## Remote workers

`python -m benchmarks.remote_workers`, raw output in `benchmarks/results/remote_workers.txt`.
Separate worker processes on one M3 Pro ran real pytest tasks from the
greenhouse fixture, before connection pooling and server-side waiting were
added: 24 tasks per trial, 3 trials, one warm-up run.

| Workers | Tasks/s (median) | Attempt p50 / p95 | Run p50 / p95 |
|---|---|---|---|
| 1 | 5.3 | 176 / 198 ms | 4.3 / 4.5 s |
| 2 | 9.5 | 200 / 232 ms | 2.5 / 2.7 s |
| 4 | 15.8 | 233 / 276 ms | 1.5 / 1.5 s |

No errors. An idle acquire call took 5.1 ms (p50) and 9.3 ms (p95). The
coordinator used 3.8 CPU seconds and peaked at 60 MB. Run p95 comes from only
12 runs. Loopback networking and `fsync=off` flatter these numbers.

## Delivery comparison

`python -m benchmarks.delivery`, raw output in `benchmarks/results/delivery.txt`. Four
workers, no-op tasks, three interleaved trials per mode. `local-wake` is a
benchmark-only control where the server waits in memory.

| Mode | Lag p50 / p95 | Tasks/s | Idle DB connections/s |
|---|---|---|---|
| Poll every 500 ms (then the default) | 243 / 353 ms | 42-55 | 15 |
| Poll every 50 ms | 23 / 54 ms | 91-93 | 129 |
| local-wake | 12 / 13 ms | 93-99 | 8 |
| Redis Streams | 17 / 21 ms | 77-84 | 3 |

No errors. One machine, one coordinator, 24 lag samples per mode, no
persistence in either store. No-op tasks exaggerate per-task overhead.

## Pooling and waiting

`python -m benchmarks.pool`, raw output in `benchmarks/results/pool.txt`, same
workload as the delivery comparison.

| Mode | Lag p50 / p95 | Tasks/s | Idle DB operations/s |
|---|---|---|---|
| Before | 246 / 353 ms | 54 | 15 |
| Pool only | 296 / 504 ms | 76-77 | 14 |
| Wait only | 12 / 13 ms | 96-99 | 2 |
| Pool and wait | 6 / 9 ms | 201-211 | 2 |

No errors. These are no-op tasks; with real tests, execution time dominates.

## Telemetry overhead

`python -m benchmarks.telemetry`, raw output in `benchmarks/results/telemetry.txt`.
Eight trials per mode in alternating order, exporting to a local file. Each
trial averaged 5 local runs and then ran 180 no-op tasks through one gRPC
worker with 4 slots in the same process.

| Measure (median) | Off | On |
|---|---|---|
| One span | 0.2 µs | 16 µs |
| One metric update | 0.1 µs | 5 µs |
| Local run | 298 ms | 311 ms |
| Coordinated tasks/s | 154 | 145 |
| CPU per coordinated task | 13.0 ms | 13.3 ms |

The local run ranges overlap (286-327 ms off, 296-334 ms on), so that
difference is inconclusive. Throughput of no-op tasks fell about 6%. With real
tests, execution time dominates. Network export was not measured.

## First run

`python scripts/clean_room.py`, raw output in `benchmarks/results/clean-room.txt`.
The script copies the project into a new directory, creates a virtual
environment, installs from the lock file, and runs `examples/quickstart.py`.
Python 3.13 and Git were already installed.

| Run | Install | Quickstart | Total |
|---|---|---|---|
| pip cache warm | 8.8 s | 1.9 s | 10.8 s |
| `PIP_NO_CACHE_DIR=1` | 18.6 s | 1.9 s | 20.5 s |

Both runs ended with PASS. Each is a single trial on one machine and one
network. The install time covers `requirements-dev.lock`, the same set the
README installs, which includes the server, telemetry, and development tools.
Cloning the repository and installing Python or Git are not included.


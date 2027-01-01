# ChangeSafety

[![CI](https://github.com/skandvj/changesafety/actions/workflows/changesafety-shadow.yml/badge.svg)](https://github.com/skandvj/changesafety/actions/workflows/changesafety-shadow.yml)
[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Python 3.13](https://img.shields.io/badge/python-3.13-blue.svg)](https://www.python.org/)

ChangeSafety maps what a Git change can affect, chooses the tests that change
needs, and returns a verdict. It plans the checks that should run, and runs
approved checks in a clean copy of the head commit.

- **Explained impact.** Each affected file comes with the dependency path that
  connects it to the change.
- **Approval outside the repository.** A change cannot quietly remove or weaken
  its own required checks.
- **Conservative verdicts.** Unknown coverage or missing evidence never counts
  as a pass.
- **Durable execution.** Optionally store runs in PostgreSQL and spread checks
  across workers that recover from crashes.
- **Resilience checks.** Break a dependency in disposable containers and check
  how the service responds.

This is early software (0.x). Formats and commands may change between versions.

## Contents

[Setup](#setup) · [Quick start](#quick-start) · [How it works](#how-it-works) ·
[Commands](#commands) · [Durable mode](#durable-mode) ·
[Remote workers](#remote-workers) · [Resilience checks](#resilience-checks) ·
[Observability and CI](#observability-and-ci) · [Dashboard](#dashboard) ·
[Test selection](#test-selection) ·
[Recorded usage](#recorded-usage-experimental) · [Limitations](#limitations) ·
[Documentation](#documentation) · [Contributing](#contributing)

## Setup

Requires Python 3.13, Git 2.45 or newer, and macOS or Linux. ChangeSafety is
installed from source and is not published on PyPI.

```sh
git clone https://github.com/skandvj/changesafety.git
cd changesafety
python3.13 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.lock
pip install --no-build-isolation --no-deps -e .
```

## Quick start

```sh
python examples/quickstart.py
```

This creates a throwaway repository, analyzes one change, writes an approval
file, plans, runs the checks, and prints the verdict. It takes a few seconds.
In one trial on an Apple M3 Pro with Python 3.13 and Git already installed, a
clean install plus this first run took 21 seconds ([measurement](benchmarks/results/clean-room.txt)).

For CI-style output:

```sh
python examples/shadow_ci.py /tmp/cs-evidence               # PASS
python examples/shadow_ci.py /tmp/cs-evidence-bad --break   # FAIL
```

On a repository that already has `changesafety.yaml`, the everyday command is:

```sh
# Review this file before using it on a real repository.
changesafety approval-template --repo /tmp/greenhouse-demo > /tmp/approval.yaml
changesafety check --repo /tmp/greenhouse-demo --approval /tmp/approval.yaml
```

`check` compares `HEAD~1` with `HEAD` unless you pass `--base` and `--head`.
It prints the changed files, the affected parts, the checks that ran, and the
verdict. Add `--verbose` for the full analysis and plan, or `--json` for
scripts. You can pass `--approval`, or set `CHANGESAFETY_APPROVAL`. If the
approval file uses `trust: attested`, `check` treats the head commit as
trusted and prints that commit. Pass `--trust-head` if you want to name the
commit yourself. Run `changesafety --help` for the command list, or
`changesafety check --help` for flags and examples.

Step by step, if you want each stage separately:

```sh
python examples/make_demo_repo.py /tmp/greenhouse-demo
changesafety analyze --repo /tmp/greenhouse-demo --base HEAD~1 --head HEAD

# Review this file before using it on a real repository.
changesafety approval-template --repo /tmp/greenhouse-demo --base HEAD~1 --head HEAD > /tmp/approval.yaml
changesafety plan --repo /tmp/greenhouse-demo --base HEAD~1 --head HEAD --approval /tmp/approval.yaml

HEAD_SHA=$(git -C /tmp/greenhouse-demo rev-parse HEAD)
changesafety verify --repo /tmp/greenhouse-demo --local --plan <PLAN_ID> --approval /tmp/approval.yaml --trust-head $HEAD_SHA
changesafety report --repo /tmp/greenhouse-demo <RUN_ID>
```

Replace `<PLAN_ID>` and `<RUN_ID>` with the values printed by `plan` and
`verify`. To try your own repository, start from the
[minimal manifest](examples/minimal/changesafety.yaml) and commit it in both
revisions being compared. The [reference](docs/reference.md) lists every field.

**Tests run with your user's privileges. Only verify code you trust.**

## How it works

```mermaid
flowchart LR
  G[Two commits] --> A[Analyze impact]
  A --> P[Plan checks]
  O[Approval file] --> P
  P --> V[Run approved checks]
  V --> R[Verdict and evidence]
```

1. `analyze` compares two commits and follows imports and declared
   dependencies to find what may be affected.
2. `plan` turns that into a list of checks, limited to what an approval file
   kept outside the repository allows.
3. `verify` runs the checks in a clean copy of the head commit and stores the
   evidence.

By default ChangeSafety runs in shadow mode: it also runs the full suite and
reports any failure the selection missed. The [architecture guide](docs/architecture.md)
has the details.

## Commands

| Command | Purpose |
|---|---|
| `check` | Everyday command: analyze, plan, and run the approved checks |
| `analyze` | Impact facts. Options: `--compare merge-base`, `--manifest`, `--format json`, `--include-graph` |
| `approval-template` | Draft approval policy |
| `plan` | Dry-run plan, stored for later |
| `verify --local` | Execute a plan. `--record-usage` adds an experimental prediction |
| `report` | Show a stored run |
| `summary` | Progress, timing, and retries of a run |
| `migrate`, `serve`, `worker` | Durable mode |
| `remote-worker` | Run checks for a coordinator over gRPC |
| `failspec check`, `pull`, `quarantine`, `release` | Manage resilience checks |

State goes to `~/.local/state/changesafety` unless `--state-dir` is given.

| Exit | Meaning |
|---|---|
| 0 | PASS, or a command without a verdict succeeded |
| 1 | FAIL |
| 2 | INCONCLUSIVE |
| 3 | ERROR |
| 4 | Invalid input or configuration |

## Durable mode

Requires PostgreSQL binaries on `PATH`. For a self-contained demo:

```sh
python examples/coordinator_demo.py
```

To run it yourself, point `CHANGESAFETY_DSN` at a database and set
`CHANGESAFETY_API_TOKEN` (16+ characters). Then, in separate terminals:

```sh
changesafety migrate
changesafety serve --repo REPO --approval APPROVAL
changesafety worker --repo REPO --approval APPROVAL
```

The API listens on `127.0.0.1:8765`. See [contracts](docs/contracts.md).

## Remote workers

```sh
python examples/remote_demo.py
```

The demo starts two workers, kills one mid-task, and shows the other finishing
its work. To run it yourself, also set `CHANGESAFETY_WORKER_TOKEN` (different
from the API token). The worker needs only that variable:

```sh
changesafety serve --repo REPO --approval APPROVAL --grpc 127.0.0.1:8766
changesafety remote-worker --coordinator 127.0.0.1:8766 --concurrency 2
```

Addresses other than localhost need `--tls-cert` and `--tls-key` on the server
and `--ca` on the worker. Stop a worker with Ctrl-C to let it finish its
current tasks.

The coordinator reuses up to 10 database connections (`--db-pool`) and holds
idle workers' requests until work arrives (`--no-wait` turns that off).

### Optional Redis delivery

```sh
python examples/remote_demo.py --redis
```

For your own setup, set `CHANGESAFETY_REDIS_URL` and add `--redis` to `serve`.
It is off by default; see [ADR 0011](docs/adr/0011-redis-delivery.md) for the
measurements.

## Resilience checks

Requires Docker.

```sh
changesafety failspec pull
python examples/failspec_demo.py
python examples/failspec_demo.py --break cache   # or --break store
```

## Observability and CI

```sh
changesafety summary <RUN_ID> --repo /tmp/greenhouse-demo
python examples/remote_demo.py --telemetry
python examples/ci_verdicts.py /tmp/cs-verdicts
```

`summary` needs no setup. Traces and metrics are optional and go only where
you send them, such as a local file or an OpenTelemetry backend.
`--log-format json` gives structured logs. The [observability guide](docs/observability.md)
covers setup, metric names, and handling each exit code in CI.

## Dashboard

An optional read-only web view of a coordinator's runs. Needs Node.js 20.9 or
newer.

```sh
cd dashboard && npm ci && npm run build && cd ..
python examples/dashboard_demo.py
```

See the [dashboard guide](docs/dashboard.md).

## Test selection

Local `check` and `verify` record a pytest full suite, then choose tests for
later changes. The default is shadow: every test still runs, and the report
says which tests would have been chosen. To run only the chosen tests, set
`test_selection: selected` in the approval file. If there is no recording, or
the selector fails, every test still runs.

On five unused projects, the selector caught 97 of 100 planted bugs and was
fully safe on 79 of 100. See the [test selection guide](docs/test-selection.md).

## Recorded usage (experimental)

`verify --record-usage` records which files each test file uses. On later
runs it reports which test files that recording would have selected and
whether it would have missed a failure. The prediction is advisory, and the
full suite still runs.

```sh
python examples/usage_demo.py
```

See the [recorded usage guide](docs/usage-recording.md).

## Limitations

- Python is the only language analyzed, and pytest is the only test runner.
  Dependencies involving other files must be declared.
- Plans use only static imports and declared dependencies. An undeclared
  runtime dependency can be missed.
- Execution is not a sandbox. Tests share ChangeSafety's Python environment.
- Only the pytest process itself is guaranteed to import the checked commit.
  Child processes started by tests can load an installed copy.
- Repositories containing symlinks or submodules cannot be executed.
- Each coordinator serves one repository. The HTTP API uses one shared token
  and listens only on localhost.
- Remote workers are trusted and have been tested only on a single machine.
- Resilience checks support one built-in fixture with a fixed interface.
- Stored runs, usage recordings, and telemetry files are not cleaned up
  automatically.
- The dashboard has no login and must stay on localhost.

The [threat model](docs/threat-model.md) and [ADRs](docs/adr/) have details.

## Documentation

| Topic | Pages |
|---|---|
| Using ChangeSafety | [Reference](docs/reference.md), [Contracts](docs/contracts.md), [Observability](docs/observability.md), [Dashboard](docs/dashboard.md), [Test selection](docs/test-selection.md), [Recorded usage](docs/usage-recording.md) |
| Design | [Architecture](docs/architecture.md), [Graph semantics](docs/graph-semantics.md), [Invariants](docs/invariants.md), [Decision records](docs/adr/) |
| Security | [Threat model](docs/threat-model.md), [Security policy](SECURITY.md), [Dependencies](docs/dependencies.md) |
| Evaluation | [Benchmarks](docs/benchmark-method.md), [Alternatives](docs/alternatives.md) |
| History | [Changelog](CHANGELOG.md) |

The [documentation index](docs/README.md) describes each page.

## Contributing

Bug reports and pull requests are welcome. Read
[CONTRIBUTING.md](CONTRIBUTING.md) first. To check a change:

```sh
ruff check && ruff format --check
mypy
pytest
```

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
Everyone taking part is expected to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).

## License

Copyright 2026 Skand Vijay. Licensed under the [Apache License 2.0](LICENSE).

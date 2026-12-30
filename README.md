# ChangeSafety

[![CI](https://github.com/skandvj/changesafety/actions/workflows/changesafety-shadow.yml/badge.svg)](https://github.com/skandvj/changesafety/actions/workflows/changesafety-shadow.yml)

ChangeSafety explains what a change between two Git commits may affect, plans
the checks that should run, and runs approved checks in a clean copy of the
head commit.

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
On a fresh machine with Python 3.13 and Git already installed, a clean install
plus this first run took 21 seconds ([measurement](benchmarks/results/clean-room.txt)).

For CI-style output:

```sh
python examples/shadow_ci.py /tmp/cs-evidence          # PASS
python examples/shadow_ci.py /tmp/cs-evidence-bad --break   # FAIL
```

Step by step:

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

## Commands

| Command | Purpose |
|---|---|
| `analyze` | Impact facts. Options: `--compare merge-base`, `--manifest`, `--format json`, `--include-graph` |
| `approval-template` | Draft approval policy |
| `plan` | Dry-run plan, stored for later |
| `verify --local` | Execute a plan |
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

## Limitations

- Python is the only language analyzed, and pytest is the only test runner.
  Dependencies involving other files must be declared.
- Only static imports and declared dependencies are seen. An undeclared
  runtime dependency can be missed.
- Execution is not a sandbox. Tests share ChangeSafety's Python environment.
- Repositories containing symlinks or submodules cannot be executed.
- Each coordinator serves one repository. The HTTP API uses one shared token
  and listens only on localhost.
- Remote workers are trusted and have been tested only on a single machine.
- Resilience checks support one built-in fixture with a fixed interface.
- Stored runs and telemetry files are not cleaned up automatically.
- The dashboard has no login and must stay on localhost.

The [threat model](docs/threat-model.md) and [ADRs](docs/adr/) have details.

## Documentation

[Architecture](docs/architecture.md) ·
[Graph semantics](docs/graph-semantics.md) · [Reference](docs/reference.md) ·
[Contracts](docs/contracts.md) · [Invariants](docs/invariants.md) ·
[Observability](docs/observability.md) · [Dashboard](docs/dashboard.md) ·
[Alternatives](docs/alternatives.md) ·
[Threat model](docs/threat-model.md) · [Benchmarks](docs/benchmark-method.md) ·
[ADRs](docs/adr/) · [Dependencies](docs/dependencies.md) · [Changelog](CHANGELOG.md)

## Development

```sh
pytest
ruff check && ruff format --check
mypy
python -m benchmarks.run
```

See [CONTRIBUTING.md](CONTRIBUTING.md) to propose a change and
[SECURITY.md](SECURITY.md) to report a vulnerability. Everyone taking part is
expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## License

Copyright 2026 Skand Vijay. Licensed under the [Apache License 2.0](LICENSE).

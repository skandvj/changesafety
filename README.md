<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/assets/logo-dark.png">
    <img src="site/assets/logo-light.png" alt="ChangeSafety" width="288">
  </picture>
</p>

<p align="center">When code changes, run what it needs.</p>

<p align="center">
  <a href="https://github.com/skandvj/changesafety/actions/workflows/changesafety-shadow.yml"><img src="https://github.com/skandvj/changesafety/actions/workflows/changesafety-shadow.yml/badge.svg" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue.svg" alt="License"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.13-blue.svg" alt="Python 3.13"></a>
</p>

ChangeSafety maps what a Git change can affect, chooses the tests that change
needs, and returns a verdict. Analysis reads Git objects. It does not run the
repository, and it does not send the source to a model.

This is early software (0.x). Formats and commands may change between versions.

## Setup

Requires Python 3.13, Git 2.45 or newer, and macOS or Linux. The package is
on [PyPI](https://pypi.org/project/changesafety/).

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install changesafety
```

Automatic analysis is Python. Other files need declared dependencies. Checks
are pytest. Source install remains available for contributors; see
[CONTRIBUTING.md](CONTRIBUTING.md).

## Quick start

The built-in example lives in this repository. Keep the same virtual
environment active:

```sh
git clone https://github.com/skandvj/changesafety.git
cd changesafety
python examples/quickstart.py
```

This creates a throwaway repository, checks one change, and prints the verdict.

On a repository that already has `changesafety.yaml`:

```sh
# Review this file before using it on a real repository.
changesafety approval-template --repo /path/to/repo > /tmp/approval.yaml
changesafety check --repo /path/to/repo --approval /tmp/approval.yaml
```

`check` compares `HEAD~1` with `HEAD` unless you pass `--base` and `--head`.
Keep the approval file outside the repository. See
[getting started](docs/getting-started.md).

A passing run from the built-in example:

```text
$ changesafety check --approval ../approval.yaml
ChangeSafety
  change   0b532a7962b6 → c307d54e999b
  mode     shadow

Changed (1)
  modified     src/greenhouse/soil.py

Affected (3)
  irrigation, schedule, soil

Checks (5)
  SUCCESS       irrigation-unit
  SUCCESS       irrigation-integration
  SUCCESS       schedule-unit
  SUCCESS       soil-unit
  SUCCESS       @full-suite

Shadow: selected 4 of 9 checks; failures missed by selection: 0

PASS
```

**Tests run with your user's privileges. Only verify code you trust.**

## Modes

Two settings. Both start in shadow.

| Setting | Default · shadow | Optional · selected |
|---|---|---|
| Checks | Full suite once. The report names the checks for the change | Change checks only |
| Tests | Every test. The report names the choice | Chosen tests. No recording runs every test |

Selected can cut CI time. Use it only after reports show no missed failures.
If there is no recording, or the selector fails, every test still runs.

On five unused projects, the selector caught 99 of 100 planted bugs and was
fully safe on 93 of 100. See [test selection](docs/test-selection.md).

## CI

The same `check` command runs in GitHub Actions. `actions/checkout` needs
`fetch-depth: 0` so the base commit is available. This repository runs that
check in shadow on pull requests and on `main`: every test still runs, and
the report says which tests the change needed. The approval file is read from
the base commit. If the base commit has no manifest yet, CI runs pytest.
There is no published GitHub Action yet. See [logs and CI](docs/observability.md).

| Exit | Meaning |
|---|---|
| 0 | Pass |
| 1 | Fail |
| 2 | Inconclusive |
| 3 | Error |
| 4 | Invalid input |

## Limits

- Python and pytest today. Other files need declared dependencies.
- An undeclared runtime dependency can be missed.
- Execution is not a sandbox.
- Shadow still runs the full suite. Default CI time does not drop.

The [threat model](docs/threat-model.md) has the rest.

## Documentation

| Topic | Pages |
|---|---|
| Start | [Getting started](docs/getting-started.md), [Agents](docs/agents.md), [Test selection](docs/test-selection.md) |
| Use | [Manifest](docs/reference.md), [Approval and results](docs/contracts.md), [Logs and CI](docs/observability.md) |
| Design | [Architecture](docs/architecture.md), [Dependency graph](docs/graph-semantics.md), [Decision records](docs/adr/) |
| Security | [Threat model](docs/threat-model.md), [Security policy](SECURITY.md) |
| Evaluation | [Benchmarks](docs/benchmark-method.md), [Alternatives](docs/alternatives.md) |

Optional pieces live in [getting started](docs/getting-started.md): durable
mode, remote workers, resilience checks, the dashboard, and recorded usage.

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

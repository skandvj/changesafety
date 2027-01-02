# Guide for coding agents

This file is for AI coding assistants working on ChangeSafety. Human
contributors should start with [CONTRIBUTING.md](CONTRIBUTING.md).
Agents that only need to verify a change in another repository should
read [docs/agents.md](docs/agents.md). Claude Code should read
[CLAUDE.md](CLAUDE.md), which imports this file.

## Setup and checks

Use Python 3.13.

```sh
python3.13 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.lock
pip install --no-build-isolation --no-deps -e .

ruff check && ruff format --check
mypy
pytest tests/unit tests/property   # quick
pytest                             # full suite, a few minutes
```

To verify a user change:

```sh
changesafety check --approval ../approval.yaml --json
changesafety check --approval ../approval.yaml --worktree --json
```

Integration tests need PostgreSQL binaries on `PATH`, Redis tests need
`redis-server`, FailSpec tests need Docker and
`changesafety failspec pull`, and dashboard tests need a fresh
`npm run build` in `dashboard/`. Tests skip when these are missing, so report
which ones were skipped.

## Layout

Source is in `src/changesafety/`.

| Path | Responsibility |
|---|---|
| `git/` | Read-only access to Git objects |
| `analysis/` | Manifest parsing, classification, and language analyzers |
| `graph/` | Language-neutral impact search |
| `planning/`, `policy/` | Plans, approval, and verdicts |
| `executors/` | Running approved checks |
| `selector/` | Vendored per-test selector used after a recording exists |
| `storage/`, `coordinator/` | Local and PostgreSQL storage, scheduling, HTTP API |
| `remote/`, `dispatch/` | gRPC workers and work delivery |
| `failspec/` | Resilience contracts and disposable fixtures |
| `telemetry/` | Optional traces, metrics, and structured logs |
| `dashboard/` | Optional read-only Next.js view of the API |
| `evidence/`, `cli/` | Output formats and the command line |

Read `docs/architecture.md`, `docs/invariants.md`, and `docs/threat-model.md`
before changing behavior. [`docs/adr/`](docs/adr/) explains earlier design decisions.

## Hard rules

- Analysis reads committed Git objects and never executes repository content.
- Only `executors/` runs repository code, and only after approval and trust
  checks.
- Uncertainty is a coverage gap. Missing evidence is never success.
- Identical inputs must produce identical reports and plan IDs. Sort any
  output built from sets.
- Keep `graph/`, `planning/`, and `policy/` free of language-specific parsing.
- Register analyzers and executors explicitly. No dynamic plugin loading.
- FailSpec faults apply only to containers FailSpec created. Never accept
  hosts, commands, or images in contracts.
- In `storage/postgres.py`, lock the run or worker row before task rows. Keep
  transactions short, never nest `conn()` or `tx()`, and never hold one during
  test execution.
- Telemetry must never affect results. Pass it only identifiers, counts, and
  fixed values, and declare new metrics and labels in `telemetry/__init__.py`.
- Recorded usage (`--record-usage`) is advisory. It must never change a plan,
  what runs, or a verdict, and its failures must not fail a run.
- Test selection defaults to shadow: the full suite still runs. Selected test
  selection may skip unselected tests. A missing recording or a selector error
  must run the full suite.
- Add a new numbered migration. Never edit an existing one.
- Edit `remote/worker.proto` and run `scripts/gen_proto.sh`. Never edit the
  generated `worker_pb2*.py` files.

## Making changes

- Keep the change focused and match the surrounding style.
- Add a regression test for every bug fix. Do not weaken an existing assertion
  to make a change pass.
- Bump `ANALYZER_VERSION`, `PLANNER_VERSION`, `Limits.version`, or the
  component's own version when its output changes. Give breaking format
  changes a new schema version.
- Update `docs/`, and add a `CHANGELOG.md` entry for user-visible changes.
- Use synthetic data in tests and examples.
- Ask before adding a dependency. Pin it and record its license in
  `docs/dependencies.md`.

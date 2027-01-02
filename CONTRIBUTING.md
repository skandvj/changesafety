# Contributing

Bug reports, fixes, documentation, and new features are welcome. Please follow
the [Code of Conduct](CODE_OF_CONDUCT.md).

## Before you start

- For a bug, open an issue with the command you ran, what you expected, and
  what happened. Use a small synthetic example and leave out private code.
- For a security problem, follow [SECURITY.md](SECURITY.md).
- For a small fix, you can open a pull request directly.
- For a new feature or a change to a file format, open an issue first so we
  can agree on the approach.

## Set up

Clone this repository and install from source:

```sh
git clone https://github.com/skandvj/changesafety.git
cd changesafety
python3.13 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.lock
pip install --no-build-isolation --no-deps -e .
```

Some tests need extra tools and are skipped without them:

| Tests | Need |
|---|---|
| `tests/integration` | PostgreSQL binaries (`initdb`, `pg_ctl`) on `PATH` |
| `tests/integration/test_streams.py` | `redis-server` 6.2 or newer on `PATH` |
| `tests/integration/test_dashboard.py` | Node.js and a built dashboard (`cd dashboard && npm ci && npm run build`) |
| `tests/e2e/test_failspec_docker.py` | Docker, then `changesafety failspec pull` |

The tests start and stop their own temporary PostgreSQL and Redis servers.

## Check your change

```sh
ruff check --fix && ruff format
mypy
pytest tests/unit tests/property   # quick
pytest                             # everything, takes a few minutes
```

## Rules the code follows

- Analysis reads committed Git objects and never executes repository content.
- Only `executors/` runs repository code, and only after approval and trust
  checks.
- Missing or uncertain evidence must never produce PASS. Report what cannot be
  analyzed as a gap.
- The same inputs must give the same report and plan ID.
- Keep `graph/`, `planning/`, and `policy/` independent of any one language.
- Register analyzers and executors in code. There is no dynamic plugin loading.
- FailSpec contracts must not accept hosts, commands, or images from users.
  Faults apply only to containers that FailSpec created.
- In `storage/postgres.py`, lock the run or worker row before task rows. Keep
  transactions short, never nest `conn()` or `tx()`, and never hold one while
  a test runs.
- If behavior changes, bump the matching version: `ANALYZER_VERSION`,
  `PLANNER_VERSION`, `Limits.version`, or the analyzer's or executor's own
  version. A breaking format change needs a new schema version.
- Add a new numbered file in `storage/migrations/` for schema changes. Do not
  edit an existing one.

Read [docs/invariants.md](docs/invariants.md) before changing any of this.

## Extending ChangeSafety

Paths are relative to `src/changesafety/`.

- **A new language.** Implement `ArtifactAnalyzer` from
  `analysis/analyzers.py`, add it to the suite in
  `tests/e2e/test_analyzer_contract.py`, and register it in
  `default_registry()` in `analysis/python_adapter.py`.
- **A new test runner.** Implement the interfaces in `executors/contract.py`
  and register it in `executors/registry.py`, including a `recheck` function
  so the coordinator can verify remote results.
- **A new resilience fixture.** `failspec/fixture.py` is currently written for
  the single `greenhouse-service` fixture, so please open an issue first.

## Pull requests

1. Fork the repository and create a branch.
2. Keep each pull request focused on one change.
3. Add tests for changed behavior. For a bug, add a test that fails without
   the fix.
4. Update the docs in `docs/` and add a line under `Unreleased` in
   [CHANGELOG.md](CHANGELOG.md) if users will notice the change. Record
   significant design decisions as a new file in [`docs/adr/`](docs/adr/).
5. If you add a dependency, pin it and list its license in
   `docs/dependencies.md`.

If you use an AI coding assistant, point it at [AGENTS.md](AGENTS.md). You are
responsible for reviewing and testing whatever you submit.

Submit only work you have the right to share. Contributions are accepted under
the [Apache License 2.0](LICENSE).

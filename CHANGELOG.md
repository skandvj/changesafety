# Changelog

Notable changes to ChangeSafety are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). While the version is
0.x, any minor release may include breaking changes.

## Unreleased

### Changed

- The package metadata no longer marks ChangeSafety as private. The first
  PyPI upload is 0.7.1.
- Install instructions use `pip install changesafety`. Source install remains
  available for contributors.

## 0.7.0 - 2027-01-01

### Added

- `check --json` now includes `reasons`, `selected_tests`, `source`, and
  `next`, so a person or coding agent can act without scraping the text
  report. See `docs/agents.md`.
- `--worktree` analyzes uncommitted files for a local agent loop. Default
  `check` and CI still read committed Git objects only. A worktree pass is
  not a CI verdict.
- `CLAUDE.md` imports `AGENTS.md`.

### Changed

- Shadow mode runs the full suite once and reads named check results from
  that run. `check` prints progress while the suite is running.
- This repository treats `CLAUDE.md` as approved documentation, so adding
  that file later is not an unowned-path gap.

### Added

- Per-test selection for local `check` and `verify`. The default is shadow:
  the full suite still runs, and the report shows which tests would have
  been chosen. Set `test_selection: selected` in the approval file to run
  only those tests. A missing recording or a selector error runs every test.
  See `docs/test-selection.md`. Clean score on unused projects: 99/100
  caught, 93/100 fully safe.
- `changesafety check`, which analyzes, plans, and verifies one change and
  prints a short result. `--base` and `--head` default to `HEAD~1` and `HEAD`.
- Friendlier command-line help: grouped commands, flag descriptions, examples,
  `--json`, `CHANGESAFETY_APPROVAL`, and `NO_COLOR`.
- A landing page and docs site. Build it with `python3.13 scripts/build_site.py`.
- The landing headline starts with a lowercase w.
- Exit codes on the landing page stay in a horizontal row on small screens.
- Pull requests in this repository run `changesafety check` in shadow after
  the base commit has a manifest. Shadow still runs every test.
- Pytest keeps absolute `PATH` entries so tests can find tools such as
  `initdb`. Relative `PATH` entries are still ignored.
- Checkouts contain committed files only, so dashboard tests skip inside
  check. CI still runs them after the dashboard is built.

- Experimental `verify --record-usage`, which records the files each test file
  uses and reports, for advice only, which test files an earlier recording
  would have selected. See `docs/usage-recording.md` and
  `examples/usage_demo.py`.
- `examples/quickstart.py`, which runs the whole local flow in one command,
  and `examples/minimal/changesafety.yaml`.
- `scripts/clean_room.py`, which times a fresh install and first run.
- An optional read-only dashboard in `dashboard/`, with
  `examples/dashboard_demo.py`.
- `GET /v1/runs` and `GET /v1/runs/{id}/view` for the dashboard.
- A comparison with existing tools in `docs/alternatives.md`.
- `scripts/audit_deps.py`, which checks pinned Python packages for known
  vulnerabilities. CI runs it.
- Full dependency explanations, with line numbers and import statements, and
  gaps that need fallback evidence in the dashboard and its view.
- `changesafety summary` and `GET /v1/runs/{id}/summary`, showing progress,
  timing, retries, coverage gaps, and fault results for one run.
- Optional OpenTelemetry traces and metrics (`--telemetry`,
  `CHANGESAFETY_TELEMETRY`, and the `telemetry` extra).
- JSON logs for the coordinator and workers (`--log-format json`).
- `examples/ci_verdicts.py`, which checks the exit code of every verdict.

### Changed

- The README is a short start page. Install, `check`, modes, and the clean
  score stay there. Longer setup for durable mode, remote workers, and
  resilience checks moved to `docs/getting-started.md`.
- The README shows the ChangeSafety logo.
- `analyze`, `plan`, `approval-template`, and `check` default `--base` to
  `HEAD~1` and `--head` to `HEAD`.
- The dashboard refuses to send the API token over plain HTTP to another
  machine and gives up on a silent coordinator after 15 seconds
  (`CHANGESAFETY_TIMEOUT_SECONDS`).
- Canceled runs are labeled as canceled, and explanation labels read in the
  direction of impact.
- Database migration `005_dashboard.sql` adds an index and
  `attempts.finished_ms`. Run `changesafety migrate` before starting the
  upgraded coordinator.
- A finished run's summary now reports the time until it finished. Before, the
  elapsed time kept growing after the run ended.
- The public repository is `skandvj/changesafety`. The old
  `skandvj/changesafety-py` URL redirects.
- Database migration `004_observability.sql` adds two columns. Run
  `changesafety migrate` before starting the upgraded coordinator.
- `serve` now cleans up and exits normally on SIGTERM.

### Fixed

- pytest checks now import code from the checked commit's source roots. Before,
  a copy of the same package installed beside ChangeSafety could be tested in
  its place and produce a false PASS. If a module defined in the checkout is
  still loaded from elsewhere, the result is UNSUPPORTED. Plans created by
  earlier versions must be created again, and remote workers must be upgraded.
- The dashboard no longer says every required check passed while a run is
  still in progress.
- Informational flags are no longer colored as INCONCLUSIVE, and violations
  and blockers appear once on finished runs.
- Artifact links work when a file name contains characters such as `#` or `?`.

## 0.6.0 - 2026-12-29

First public release.

### Added

- Impact analysis between two Git commits, with an explanation path for each
  affected file and visible coverage gaps.
- Classification of all tracked files and declared dependencies between them
  (manifest v2).
- Deterministic verification plans, an approval file kept outside the
  repository, and detection of weakened required checks.
- Local pytest execution with PASS, FAIL, INCONCLUSIVE, and ERROR verdicts,
  JSON evidence, and JUnit output.
- Durable runs in PostgreSQL with an HTTP coordinator, leases, fencing tokens,
  and bounded retries.
- Remote workers over gRPC with connection pooling and server-side waiting.
- Optional work delivery through Redis Streams.
- FailSpec resilience checks in disposable Docker containers using Toxiproxy.

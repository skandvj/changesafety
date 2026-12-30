# ADR 0016: Dashboard and first-run setup

**Problem.** Run records are JSON, which is hard to scan. New users also had
to follow several commands before seeing a verdict.

**Decision.**

- The dashboard is a separate Next.js app in `dashboard/`. It is optional and
  is not part of the Python package.
- Pages render on the server. The server holds the API token and calls the
  coordinator. The browser never sees the token.
- The dashboard only reads. The coordinator gained two read-only routes,
  `GET /v1/runs` and `GET /v1/runs/{id}/view`, and the dashboard also uses the
  existing artifact route. The view copies the stored verdict and flags.
- The dashboard claims success only when the stored verdict is PASS. Flags
  are stored when a run ends, so having none earlier means nothing.
- The dashboard follows the same transport rule as `changesafety summary`:
  plain HTTP only to localhost, no redirects, and a 15-second limit.
- `attempts.finished_ms` stores how long each attempt ran, so the timeline
  does not depend on clock differences between machines.
- `examples/quickstart.py` runs the whole local flow in one command.
  `examples/minimal/changesafety.yaml` is the smallest manifest.
  `scripts/clean_room.py` measures a fresh install.

**Alternatives.** Serving pages from the Python coordinator, which avoids
Node.js but means writing HTML by hand. Letting the browser call the API
directly, which would expose the token to the browser.

**Trade-offs.** The dashboard adds a second toolchain and about 90 npm
packages. It has no login, so it must stay on localhost. Next.js needs
`unsafe-inline` scripts in its content security policy.

**Evidence.** `benchmarks/results/clean-room.txt`.

**Validation.** `tests/integration/test_service.py::test_dashboard_reads`,
`tests/e2e/test_view.py`, and `tests/integration/test_dashboard.py`, which
serves the built dashboard against a real coordinator.

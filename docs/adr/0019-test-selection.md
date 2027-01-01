# ADR 0019: Per-test selection with a shadow default

Status: accepted, 2026-12-31.

**Problem.** The product needs a way to run fewer tests without pretending
the selector is already safe enough to skip tests by default. People also
need to choose whether a run may skip tests.

**Decision.**
- Vendor the selector that was scored on unused projects. Do not change the
  frozen first-score selector.
- Local `check` and `verify` record a pytest full suite and, when an earlier
  recording exists, choose tests from committed Git objects.
- `test_selection: shadow` is the default. The full suite still runs. The
  run reports the choice and any failures that choice would have missed.
- `test_selection: selected` is opt-in. The full-suite task then runs only
  the chosen tests. A missing recording or a selector error runs every test.
- Check-level `mode: shadow | selected` is unchanged. It still decides which
  checks the plan includes.
- Recordings live in the state directory, not in the repository.
- `--record-usage` stays a separate advisory experiment.

**Clean score.** On falcon, healthchecks, anyio, patsy, and scikit-image:
97/100 bugs caught, 79/100 fully safe, 71.2% of tests skipped on average.
The earlier release targets were not met. A later unused score of the
current selector is on the [test selection](../test-selection.md) page.

**Alternatives.**
- Keep the selector out of the product until the targets are met. That
  delays use and outside reports of misses.
- Make selected mode the default. The clean score still has large misses.
- Reuse check-level `mode: selected` for test skipping. That would silently
  change an existing approval key.

**Trade-offs.** Shadow mode still pays the full-suite cost, plus recording
overhead. Selected mode can save time and can miss failures. A partial
selected run is not saved as the next recording.

**Validation.** `tests/e2e/test_selection.py`. The clean-score numbers are
in [the test selection guide](../test-selection.md).

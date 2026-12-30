# ADR 0018: Recorded usage as an advisory prediction

Status: accepted as an experiment, 2026-12-30.

**Problem.** Static, file-level import analysis is a weak basis for choosing
tests in many Python projects. Eager imports through `__init__.py` connect
most of a package, so a small change selects nearly everything. Dynamic
imports and plugin loading hide real dependencies. Mapping components to
checks by hand is also easy to get wrong.

**Decision.**
- `verify --record-usage` loads an extra pytest plugin into the full suite of
  a local shadow run. It records, per test file, which checkout files were
  executed or opened.
- `sys.monitoring` (PEP 669) observes function entry and disables each event
  after its first hit. An audit hook observes file opens and process starts.
- Later runs predict a selection from an earlier recording and compare it with
  the full suite. The result goes in an optional `usage` field of the run
  record, computed after the verdict. Plans and plan IDs are unaffected.
- Errors in recording or prediction discard the advisory output and leave the
  run intact.
- Changes with no recorded users fall back to static imports. Changes that
  cannot be explained select everything.
- `planning/usage.py` holds the rules and receives language-specific facts
  through a `Rules` object. `analysis/usage_fallback.py` supplies the Python
  facts and `executors/usage.py` handles storage and Git access.

**Alternatives.**
- Narrower static rules, such as ignoring typing-only imports. These trade
  safety for precision and still miss dynamic dependencies.
- `coverage.py` or pytest-testmon. Both are mature, but add a dependency and
  collect more detail than file-level selection needs.
- Learned selection, such as [Predictive Test Selection](https://arxiv.org/abs/1810.05286)
  or [T-TS](https://arxiv.org/abs/2509.10279). These need a large history of
  outcomes and accept a small share of missed failures. Learning fits better
  for ordering tests than for skipping them.
- Name-level analysis, such as [NameRTS](https://arxiv.org/abs/2605.25356). It
  reports good precision and safety on Python and is a candidate for later
  evaluation.
- Letting the prediction drive execution now. Deferred until shadow results
  from more projects show how often it misses failures.

**Trade-offs.** File-level selection is coarser than per-test selection, but
recordings are smaller and less sensitive to state shared inside one file.
Selecting everything for unexplained changes is conservative and reduces
savings. Linking shared fixtures relies on private pytest attributes, which is
acceptable while pytest is pinned. Recordings add state that must persist
between runs.

**Failure modes.** Constants read without a function call, values cached
across test files, and files read outside Python's `open` can hide a
dependency. Tests can tamper with the recording, which affects only advisory
output. Recording overhead can push a suite past its timeout. The
[guide](../usage-recording.md#limitations) lists further limits.

**Validation.** `tests/e2e/test_usage.py` and `examples/usage_demo.py`.

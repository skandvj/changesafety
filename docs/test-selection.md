# Test selection

ChangeSafety can watch which tests use which code, then choose tests for a
later change. The first run of a full suite records. Later runs use that
recording.

The default is **shadow**. The full suite still runs. The report says which
tests the selector would have chosen, and which failures that choice would
have missed.

**Selected** is opt-in. ChangeSafety then runs only the chosen tests. If there
is no recording, or the selector fails, it runs every test.

## Choose a mode

Keep the approval file outside the repository. `mode` still means which
checks the plan includes. `test_selection` means which tests the full suite
runs.

```yaml
mode: shadow
test_selection: shadow    # default: run every test, report the choice
# test_selection: selected  # run only the chosen tests
```

`changesafety approval-template` writes `test_selection: shadow`.

Use selected mode only when you accept that a missed test can hide a failure.
Keep shadow mode when you need the full-suite verdict.

## What a run prints

After a recording exists, `check` adds a line such as:

```text
Test selection (shadow): would run 1 of 2 tests; ran the full suite
```

The run record has a `selection` object with the mode, the chosen tests, and
whether a recording was saved.

## Clean score

These numbers come from unused projects that were not used to build the
selector. Each project has 20 planted bugs that make tests fail.

| Project | Caught | Fully safe | Tests skipped |
|---|---|---|---|
| falcon | 20/20 | 13/20 | 82.8% |
| healthchecks | 20/20 | 16/20 | 70.2% |
| anyio | 20/20 | 16/20 | 64.9% |
| patsy | 19/20 | 19/20 | 58.8% |
| scikit-image | 18/20 | 15/20 | 79.3% |
| **All five** | **97/100** | **79/100** | **71.2%** |

Caught means at least one failing test was chosen. Fully safe means every
failing test was chosen. The earlier targets were 98% caught and 95% fully
safe. Those targets were not met, which is why shadow is the default.

Three bugs were not caught: one in patsy and two in scikit-image. Twenty-one
bugs were caught but not fully safe. Two of those misses were large: a
healthchecks URL change left out 1344 failing tests, and a scikit-image
helper change left out 191 failing tests.

Overhead and competitor timings were not part of this clean score.

## Limits

- Only local `check` and `verify` use the selector. The coordinator and
  remote workers still run the planned suite.
- A recording describes one full-suite run. A selected-mode run does not
  replace that recording.
- Child processes that drop the recorder environment may hide work from the
  recording. The selector then tends to choose more tests, or the full suite.
- `--record-usage` is a separate, older, file-level experiment. It stays
  advisory. See [recorded usage](usage-recording.md).

See [ADR 0019](adr/0019-test-selection.md).

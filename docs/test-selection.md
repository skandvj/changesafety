# Test selection

ChangeSafety has two settings. They are easy to mix up because both use the
same names.

| Setting | Question it answers | Default |
|---|---|---|
| `mode` | Which checks should run? | `shadow`: run the checks for this change, then the full suite |
| `test_selection` | Which tests should the full suite run? | `shadow`: run every test, and report the choice |

This page is about `test_selection`.

ChangeSafety can watch which tests use which code, then choose tests for a
later change. The first full-suite run saves a [recording](usage-recording.md).
Later runs use it.

The default is **shadow**. Every test still runs. The report
says which tests the selector would have chosen, and which failures that choice
would have missed. Use this when you need the full-suite verdict.

**Selected** is opt-in. ChangeSafety then runs only the chosen tests. If there
is no recording, or the selector fails, it runs every test. Use this only when
you accept that a missed test can hide a failure.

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

On the first run of a history, `check` reports that there is no recording yet:

```terminal
$ changesafety check --approval ../approval.yaml
notice: only committed content is analyzed; uncommitted changes are ignored.
notice: trusting head c307d54e999b50a5e15b2d51b0ebfdbd07feb7c7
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

Test selection (shadow): no earlier recording for this history

PASS
```

After a recording exists, `check` adds a line such as:

```terminal
$ changesafety check --approval ../approval.yaml
Test selection (shadow): would run 1 of 3 tests; ran the full suite
```

That second line is the real `check` output from `python examples/usage_demo.py` after the first run has saved a recording. Shadow mode still ran every test.

The run record has a `selection` object with the mode, the chosen tests, and
whether a recording was saved.

## Clean score

These numbers come from unused projects that were not used to build the
selector. Each project has 20 planted bugs that make tests fail.

<div class="metric-row">
  <div><strong>71.2%</strong><span>Tests skipped by ChangeSafety</span></div>
  <div><strong>28.8%</strong><span>Tests remaining vs every test today</span></div>
  <div><strong>97/100</strong><span>Bugs caught</span></div>
  <div><strong>79/100</strong><span>Fully safe</span></div>
</div>

<figure class="chart-card">
  <figcaption>Tests run if selected · unused projects</figcaption>
  <div class="legend">
    <span><i class="swatch cs"></i>ChangeSafety</span>
    <span><i class="swatch suite"></i>Every test today</span>
  </div>
  <div class="cmp">
    <div class="cmp-group">
      <strong>falcon</strong>
      <div class="cmp-pair">
        <div class="cmp-line cs" role="img" aria-label="falcon ChangeSafety: 17.2% of tests">
          <b style="--w:17.2%"></b><em>17.2%</em>
        </div>
        <div class="cmp-line suite" role="img" aria-label="falcon every test today: 100% of tests">
          <b style="--w:100%"></b><em>100%</em>
        </div>
      </div>
    </div>
    <div class="cmp-group">
      <strong>scikit-image</strong>
      <div class="cmp-pair">
        <div class="cmp-line cs" role="img" aria-label="scikit-image ChangeSafety: 20.7% of tests">
          <b style="--w:20.7%"></b><em>20.7%</em>
        </div>
        <div class="cmp-line suite" role="img" aria-label="scikit-image every test today: 100% of tests">
          <b style="--w:100%"></b><em>100%</em>
        </div>
      </div>
    </div>
    <div class="cmp-group">
      <strong>healthchecks</strong>
      <div class="cmp-pair">
        <div class="cmp-line cs" role="img" aria-label="healthchecks ChangeSafety: 29.8% of tests">
          <b style="--w:29.8%"></b><em>29.8%</em>
        </div>
        <div class="cmp-line suite" role="img" aria-label="healthchecks every test today: 100% of tests">
          <b style="--w:100%"></b><em>100%</em>
        </div>
      </div>
    </div>
    <div class="cmp-group">
      <strong>anyio</strong>
      <div class="cmp-pair">
        <div class="cmp-line cs" role="img" aria-label="anyio ChangeSafety: 35.1% of tests">
          <b style="--w:35.1%"></b><em>35.1%</em>
        </div>
        <div class="cmp-line suite" role="img" aria-label="anyio every test today: 100% of tests">
          <b style="--w:100%"></b><em>100%</em>
        </div>
      </div>
    </div>
    <div class="cmp-group">
      <strong>patsy</strong>
      <div class="cmp-pair">
        <div class="cmp-line cs" role="img" aria-label="patsy ChangeSafety: 41.2% of tests">
          <b style="--w:41.2%"></b><em>41.2%</em>
        </div>
        <div class="cmp-line suite" role="img" aria-label="patsy every test today: 100% of tests">
          <b style="--w:100%"></b><em>100%</em>
        </div>
      </div>
    </div>
    <div class="cmp-group">
      <strong>All five</strong>
      <div class="cmp-pair">
        <div class="cmp-line cs" role="img" aria-label="All five ChangeSafety: 28.8% of tests">
          <b style="--w:28.8%"></b><em>28.8%</em>
        </div>
        <div class="cmp-line suite" role="img" aria-label="All five every test today: 100% of tests">
          <b style="--w:100%"></b><em>100%</em>
        </div>
      </div>
    </div>
  </div>
</figure>

<figure class="chart-card">
  <figcaption>Safety · unused projects</figcaption>
  <div class="legend">
    <span><i class="swatch cs"></i>Fully safe</span>
    <span><i class="swatch partial"></i>Caught, some failing tests skipped</span>
    <span><i class="swatch full"></i>Missed</span>
  </div>
  <div class="stack">
    <div class="stack-row stack-key">
      <strong></strong>
      <span></span>
      <em>caught · safe</em>
    </div>
    <div class="stack-row">
      <strong>falcon</strong>
      <div class="safe-track" role="img" aria-label="falcon: 20 of 20 caught, 13 of 20 fully safe">
        <i class="safe" style="--w:65%"></i><i class="partial" style="--w:35%"></i>
      </div>
      <em>20/20 · 13/20</em>
    </div>
    <div class="stack-row">
      <strong>scikit-image</strong>
      <div class="safe-track" role="img" aria-label="scikit-image: 18 of 20 caught, 15 of 20 fully safe">
        <i class="safe" style="--w:75%"></i><i class="partial" style="--w:15%"></i>
      </div>
      <em>18/20 · 15/20</em>
    </div>
    <div class="stack-row">
      <strong>healthchecks</strong>
      <div class="safe-track" role="img" aria-label="healthchecks: 20 of 20 caught, 16 of 20 fully safe">
        <i class="safe" style="--w:80%"></i><i class="partial" style="--w:20%"></i>
      </div>
      <em>20/20 · 16/20</em>
    </div>
    <div class="stack-row">
      <strong>anyio</strong>
      <div class="safe-track" role="img" aria-label="anyio: 20 of 20 caught, 16 of 20 fully safe">
        <i class="safe" style="--w:80%"></i><i class="partial" style="--w:20%"></i>
      </div>
      <em>20/20 · 16/20</em>
    </div>
    <div class="stack-row">
      <strong>patsy</strong>
      <div class="safe-track" role="img" aria-label="patsy: 19 of 20 caught, 19 of 20 fully safe">
        <i class="safe" style="--w:95%"></i>
      </div>
      <em>19/20 · 19/20</em>
    </div>
    <div class="stack-row">
      <strong>All five</strong>
      <div class="safe-track" role="img" aria-label="All five: 97 of 100 caught, 79 of 100 fully safe">
        <i class="safe" style="--w:79%"></i><i class="partial" style="--w:18%"></i>
      </div>
      <em>97/100 · 79/100</em>
    </div>
  </div>
</figure>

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

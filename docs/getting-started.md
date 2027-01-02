# Getting started

This page gets you from install to a first verdict.

```mermaid
flowchart LR
  I[Install] --> E[Run the example]
  E --> C[Check a repository]
  C --> V[Read the verdict]
```

ChangeSafety needs [Python 3.13](https://docs.python.org/3.13/), [Git](https://git-scm.com/doc) 2.45 or newer, and macOS or Linux. Install it
from [PyPI](https://pypi.org/project/changesafety/). Automatic analysis is
Python. Other files need declared dependencies. Checks are pytest.

## 1. Install

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install changesafety
```

Source install is for contributors. Clone the repository and follow
[CONTRIBUTING.md](../CONTRIBUTING.md).

## 2. Run the built-in example

The example scripts are in the repository, not in the wheel. Keep the same
virtual environment active.

```sh
git clone https://github.com/skandvj/changesafety.git
cd changesafety
python examples/quickstart.py
```

This creates a throwaway repository, analyzes one change, writes an approval
file, runs the checks, and prints the verdict. It takes a few seconds.

To see a passing run and a failing run:

```sh
python examples/shadow_ci.py /tmp/cs-evidence
python examples/shadow_ci.py /tmp/cs-evidence-bad --break
```

## 3. Check a real repository

Commit `changesafety.yaml` in both revisions you want to compare. Start from
[`examples/minimal/changesafety.yaml`](../examples/minimal/changesafety.yaml).
The [manifest reference](reference.md) lists every field.

Keep the [approval file](contracts.md) outside the repository:

```sh
changesafety approval-template --repo /path/to/repo > /tmp/approval.yaml
```

Review that file before you use it. Then run:

```sh
changesafety check --repo /path/to/repo --approval /tmp/approval.yaml
```

`check` compares `HEAD~1` with `HEAD` unless you pass `--base` and `--head`.
It prints the changed files, the affected parts, the checks that ran, and the
verdict. Add `--verbose` for the full report, or `--json` for scripts and
coding agents. If the files are not committed yet, add `--worktree` for a
local check. See [agents](agents.md).

A passing run from the built-in example looks like this:

```terminal
$ changesafety check --repo /path/to/repo --approval /tmp/approval.yaml
notice: only committed content is analyzed; uncommitted changes are ignored.
notice: trusting head c307d54e999b50a5e15b2d51b0ebfdbd07feb7c7
ChangeSafety
  change   0b532a7962b6 → c307d54e999b
  mode     shadow
  plan     sha256:5217793ace093f81df472749e03bfee6a6852f162faaf4ac2dbb0263787aebee
  run      run-5541434378524731b3ebccc00f10135b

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

The report names two settings. Both start on the safe default.

| Setting | Default | What it controls |
|---|---|---|
| `mode` | `shadow` | Which checks the change needs. Shadow runs the full suite once and reads those check results from it. |
| `test_selection` | `shadow` | Which tests the full suite runs. Shadow runs every test and reports the choice. |

`selected` is opt-in for either setting. See [test selection](test-selection.md).

**Tests run with your user account. Only check code you trust.**

## 4. Read the result

| Result | Meaning |
|---|---|
| Pass | Every required check ran and succeeded. |
| Fail | A required check failed, or a required check was weakened. |
| Blocked | ChangeSafety could not finish the evidence it needs. This is not a pass. |

A failed check looks like this. Here `src/ferry/fares.py` changed, `fare(2)` no longer returns 6, and the required tests fail:

```terminal
$ changesafety check --approval ../approval.yaml
notice: only committed content is analyzed; uncommitted changes are ignored.
notice: trusting head 6824dc214cb888149389ad27f89d05a47d64b429
ChangeSafety
  change   0996521880dd → 6824dc214cb8
  mode     shadow
  plan     sha256:aa54671702c6af120c38879242c47be385590b56c65f611964ad1ccf70fb4010
  run      run-b06c69d451f84cab97544308254cfdc9

Changed (1)
  modified     src/ferry/fares.py

Affected (3)
  booking, fares, release

Checks (4)
  TEST_FAILED   booking-unit
  TEST_FAILED   fares-unit
  SUCCESS       release-check
  TEST_FAILED   @full-suite

Shadow: selected 3 of 5 checks; failures missed by selection: 0

Test selection (shadow): no earlier recording for this history

FAIL
Run with --verbose to see the full analysis, plan, and evidence.
```

By default, test selection stays in shadow mode: the full suite still runs,
and the report says which tests would have been chosen. See
[test selection](test-selection.md).

## 5. Optional pieces

These are not needed for a local `check`.

Durable mode needs PostgreSQL binaries on `PATH`:

```sh
python examples/coordinator_demo.py
```

To run it yourself, set `CHANGESAFETY_DSN` and `CHANGESAFETY_API_TOKEN`
(16+ characters), then:

```sh
changesafety migrate
changesafety serve --repo REPO --approval APPROVAL
changesafety worker --repo REPO --approval APPROVAL
```

Remote workers:

```sh
python examples/remote_demo.py
```

Resilience checks need Docker:

```sh
changesafety failspec pull
python examples/failspec_demo.py
```

The optional dashboard needs Node.js 20.9 or newer. See
[dashboard](dashboard.md). Recorded usage is experimental. See
[recorded usage](usage-recording.md).

## Next

- [How a check works](architecture.md)
- [Approval and results](contracts.md)
- [What ChangeSafety does not cover](threat-model.md)

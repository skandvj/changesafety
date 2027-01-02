# Overview

ChangeSafety maps what a Git change can affect, chooses the tests that change
needs, and returns a verdict.

It compares two commits, follows imports and declared dependencies, and
explains each affected part with the path that connects it to the change.
See [dependency graph](graph-semantics.md).
After a full-suite [recording](test-selection.md), later runs can choose tests from that map.
The default [shadow](test-selection.md) mode still runs every test and reports what a skip would miss.
Missing evidence never counts as a pass.

Analysis reads [Git](https://git-scm.com/doc) objects with [`ast.parse`](https://docs.python.org/3/library/ast.html). It does not run the repository
and does not send the source to a model.

```mermaid
flowchart LR
  C[Two commits] --> A[Impact map]
  A --> S[Choose tests]
  P[(Approval file)] --> S
  S --> R[Run approved checks]
  R --> V[Verdict]
```

## Start here

1. [Getting started](getting-started.md) — install the tool and check one change.
2. [Test selection](test-selection.md) — how ChangeSafety chooses tests, and why the default still runs the full suite.
3. [Manifest](reference.md) — the `changesafety.yaml` fields.
4. [Approval and results](contracts.md) — the approval file, outcomes, and APIs.

## How a check works

1. **Analyze.** ChangeSafety reads the two commits. It does not run the repository.
2. **Approve.** You keep an approval file outside the repository. A change cannot quietly weaken its own required checks.
3. **Run.** Approved checks run against the new commit.
4. **Decide.** The verdict is pass, fail, or blocked. Unknown coverage is visible.

The everyday command is:

```terminal
$ changesafety check --approval ../approval.yaml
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

That output is from the built-in greenhouse example: `src/greenhouse/soil.py` changed, and `schedule.py` and `irrigation.py` import it.

## Who this is for

ChangeSafety is for maintainers who need to know what a change affects, and
for CI owners who want to stop rerunning every test on every change.
The same command works in a [GitHub Actions](https://docs.github.com/actions) job and on a laptop. It is early
software. [Python](https://docs.python.org/3.13/) and [pytest](https://docs.pytest.org/en/stable/) are the supported analysis and test path today.
The graph and planner are language-neutral.

## More

| Topic | Pages |
|---|---|
| Using ChangeSafety | [Getting started](getting-started.md), [Agents](agents.md), [Manifest](reference.md), [Approval and results](contracts.md), [Logs and CI](observability.md), [Dashboard](dashboard.md), [Test selection](test-selection.md) |
| Design | [Architecture](architecture.md), [Dependency graph](graph-semantics.md), [Guarantees](invariants.md), [Design decisions](adr/) |
| Trust | [Threat model](threat-model.md), [Dependencies](dependencies.md) |
| Evaluation | [Benchmarks](benchmark-method.md), [Alternatives](alternatives.md) |

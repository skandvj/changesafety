# Architecture decision records

Each record explains one design decision: the problem, what was chosen, the
alternatives considered, and the trade-offs accepted.

| ADR | Title |
|---|---|
| 0001 | [Tooling and command-line conventions](0001-scope-and-tooling.md) |
| 0002 | [Git access](0002-git-access.md) |
| 0003 | [Import resolution](0003-import-resolution.md) |
| 0004 | [Impact and change facts](0004-impact-and-change-facts.md) |
| 0005 | [Analyzer interface and registry](0005-analyzer-interface.md) |
| 0006 | [Artifacts, declared dependencies, and compatibility](0006-artifacts-and-compatibility.md) |
| 0007 | [Planning, approval, and verdicts](0007-planning-and-policy.md) |
| 0008 | [Local execution and pytest evidence](0008-execution.md) |
| 0009 | [Durable coordination on PostgreSQL](0009-durable-coordination.md) |
| 0010 | [Remote workers over gRPC](0010-remote-workers.md) |
| 0011 | [Optional Redis Streams delivery](0011-redis-delivery.md) |
| 0012 | [Connection pooling and server-side waiting](0012-pooling-and-waiting.md) |
| 0013 | [FailSpec resilience executor](0013-failspec.md) |
| 0014 | [Open-source publication](0014-open-source.md) |
| 0015 | [Observability](0015-observability.md) |
| 0016 | [Dashboard and first-run setup](0016-dashboard-and-setup.md) |
| 0017 | [Importing the checked commit](0017-import-origin.md) |
| 0018 | [Recorded usage as an advisory prediction](0018-recorded-usage.md) |
| 0019 | [Per-test selection with a shadow default](0019-test-selection.md) |

## Adding a record

Create a file with the next number, such as `0019-short-title.md`, and add it
to this table. Cover the problem, the decision, alternatives, trade-offs,
failure modes, and how the decision is validated. When a later decision
replaces an earlier one, write a new record and note that in both.

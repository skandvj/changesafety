# Documentation

New here? Start with the [quick start](../README.md#quick-start). The everyday
command is `changesafety check --approval APPROVAL`. Run
`changesafety --help` for the command list.

## Using ChangeSafety

| Page | Contents |
|---|---|
| [Reference](reference.md) | Manifest fields, glob rules, and the analysis report |
| [Contracts](contracts.md) | Approval file, outcomes, pytest rules, and the coordinator and worker APIs |
| [Observability](observability.md) | Run summaries, traces, metrics, logs, and CI |
| [Dashboard](dashboard.md) | The optional read-only web view |
| [Test selection](test-selection.md) | Per-test selection, shadow default, and the clean-score numbers |
| [Recorded usage](usage-recording.md) | Experimental test selection from recorded execution |

## Design

| Page | Contents |
|---|---|
| [Architecture](architecture.md) | Components and data flow |
| [Graph semantics](graph-semantics.md) | How dependencies are represented and followed |
| [Invariants](invariants.md) | Guarantees the implementation keeps |
| [Decision records](adr/) | Why each major design choice was made |

## Security and evaluation

| Page | Contents |
|---|---|
| [Threat model](threat-model.md) | Controls and accepted risks |
| [Dependencies](dependencies.md) | Third-party packages, licenses, and provenance |
| [Benchmarks](benchmark-method.md) | Measurements and how to reproduce them |
| [Alternatives](alternatives.md) | Related tools and research |

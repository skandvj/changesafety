# Alternatives

ChangeSafety overlaps with mature tools. This page records what public
documentation said on 2026-12-29. None of these tools was installed or
benchmarked here, and none of this is evidence of adoption or of a gap in
the market.

## Selecting what to test

| Tool | What its documentation says | Overlap | Difference |
|---|---|---|---|
| [pytest-testmon](https://www.testmon.org/) | Runs only tests affected by changed files. Records which code each test executes, compares file contents, and reruns tests that failed last time | Choosing fewer tests | Uses measured coverage to skip tests. ChangeSafety plans from static imports and declared ownership, and explains each choice. Its [recorded usage](usage-recording.md) is experimental and advisory |
| [Pants `--changed-since`](https://www.pantsbuild.org/2.33/docs/using-pants/advanced-target-selection) | Finds files changed since a commit and the targets that depend on them | Change detection and dependency traversal | Pants is a full build system with its own target model |
| [Nx](https://github.com/nrwl/nx) | "Caches what didn't change, runs only what's affected" | Affected task selection | Nx works on a project graph across languages |
| [Turborepo query](https://turborepo.com/docs/reference/query) | `affectedPackages` and `affectedTasks` follow the package or task graph from changed files | Affected selection with reasons | Turborepo works at package and task level |
| [gta](https://github.com/digitalocean/gta) | Lists changed Go packages and those that depend on them | Impact of a change | Go only, package level |
| [Cosmic-hackers/changegraph](https://github.com/Cosmic-hackers/changegraph) | Builds a Python dependency graph, finds affected components, recommends tests, and explains why | Python impact analysis with explanations | Its README also describes optional AI reasoning. Not evaluated |

Explaining why something is affected is not unique to ChangeSafety.
Turborepo, Nx, and the changegraph README all describe reasons or
explanations.

## Running tests

| Tool | What its documentation says | Overlap |
|---|---|---|
| [pytest-xdist](https://github.com/pytest-dev/pytest-xdist) | Distributes tests across worker processes, for example `pytest -n auto` | Parallel execution. xdist is simpler on one machine |
| Temporal, Celery, and similar systems | General durable task execution | ChangeSafety's leases and retries solve a narrower problem and are not a replacement |

## Resilience checks

| Tool | What its documentation says | Overlap |
|---|---|---|
| [Chaos Toolkit](https://chaostoolkit.org/) | Experiments with a steady-state hypothesis, probes, actions, tolerances, and rollbacks | Declaring an experiment and judging the result |
| [Toxiproxy](https://github.com/Shopify/toxiproxy) | Network fault simulation | FailSpec uses Toxiproxy rather than replacing it |

## Research on test selection

These results are the authors' own and were not reproduced here.

| Work | Approach | Reported result |
|---|---|---|
| [NameRTS](https://arxiv.org/abs/2605.25356) (2026) | Follows definitions and uses of names in Python, pruned with earlier test runs | Skips 69.9% of test files and selects every affected test for 99.6% of 500 commits |
| BabelRTS, as measured in the NameRTS paper | File-level static dependencies | Selects every affected test for 76.6% of the same commits |
| [T-TS](https://arxiv.org/abs/2509.10279) (2025) | Machine learning on changed files, without coverage | Selects 15% of tests and detects over 95% of failures in production |
| [Predictive Test Selection](https://arxiv.org/abs/1810.05286) (2018) | Machine learning on historical outcomes | Halves infrastructure cost and reports over 95% of failures |
| [Survey of ML-based selection](https://arxiv.org/abs/2106.13891) (2021) | Review of 29 studies | Summarizes techniques, features, and metrics |

## Where ChangeSafety differs

These are design choices, not proven advantages:

- The approval file lives outside the repository, and weakening a required
  check without approval fails the run.
- Unknown coverage or missing evidence never produces PASS.
- Shadow mode runs the full suite and reports failures that selection missed.
- Analysis, planning, durable execution, and resilience checks share one
  evidence format.

## Limitations of this comparison

Documentation can lag behind releases. Commercial products such as hosted
test-impact services were not reviewed. A fair comparison would run the same
repositories through each tool and measure selected tests, missed failures,
and time.

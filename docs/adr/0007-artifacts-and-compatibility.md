# ADR 0007: Artifacts, declared dependencies, and compatibility

**Problem.** Non-Python files were invisible to the graph.

**Decision.**
- Every tracked file is classified. Manifest v2 adds `analyzers`, `artifacts`,
  `artifact_dependencies`, and per-check `environment`.
- In v2, any present artifact that is not analyzed, declared, a check input, or
  inert documentation is an `unsupported_artifact` gap, even when unchanged.
- `coverage: declared` asserts that the artifact's dependencies are fully
  declared. Such an artifact becomes a graph node. If it has no owner, it is
  covered through its declared dependents.
- Declared dependencies use exact paths and one of `DEPENDS_ON`, `SOURCES`,
  `INVOKES`, `USES_SCHEMA`.

**Why.** An unchanged script that uses a changed file is exactly the hidden
case, so gapping only changed files would be optimistic.

**Alternatives.** Gap only changed unsupported files (quieter, misses hidden
dependents). Glob endpoints (ambiguous fan-out). Accepting `GENERATES` or
`CONFIGURES` (their natural direction is reversed).

**Trade-offs.** Real polyglot repositories need broad declarations before they
can PASS. A declaration is trusted, not verified.

## Compatibility

- Manifest v1 is accepted with its original meaning. Classification is
  informational there (`out_of_scope`).
- The report schema stays `changesafety.analysis/v1`; fields were only added.
  Keys keep their names (`affected_modules`, `is_module`, step kind `import`).
- Digests differ from 0.1.0.
- Behavior changes for v1: an empty source root is a gap; `import ns` depends on
  the namespace's contents; a shared input with no checks leaves the path
  unowned; unsupported versions have a new error message.
- To migrate, set `version: 2`, move `python_roots` and `external_imports`
  under `analyzers.python`, and declare coverage. The migrating commit itself
  has a `global_manifest_change` gap.

**Validation.** 13 pre-registered scenarios in
`tests/fixtures/polyglot_expected.yaml` and the unchanged R1A suite.

# ADR 0006: Artifacts, declared dependencies, and compatibility

**Problem.** Changes to non-Python files can affect code, and code changes can
affect those files.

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
- Report keys keep Python-flavored names (`affected_modules`, `is_module`,
  step kind `import`) for both manifest versions.
- To migrate, set `version: 2`, move `python_roots` and `external_imports`
  under `analyzers.python`, and declare coverage. The migrating commit itself
  has a `global_manifest_change` gap.

**Validation.** 13 scenarios with expected results in
`tests/fixtures/polyglot_expected.yaml`.

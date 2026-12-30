# ADR 0005: R1A audit and polyglot evolution plan

Status: accepted for implementation, 2026-12-29. Written before code changes.

## Baseline

`pytest -q`: 190 passed in 11.26 s.

## Component audit

| Component | Category | Reason |
|---|---|---|
| `errors.py`, `evidence/canonical.py` | Reuse unchanged | Language-neutral |
| `graph/impact.py` | Reuse unchanged | Operates on opaque string IDs |
| `analysis/paths.py`, `analysis/ignore.py` | Reuse unchanged | Generic path logic |
| `git/adapter.py` | Reuse unchanged | Object access only (one hardening fix) |
| `limits.py` | Minor refactor | Add limits for content sniffing |
| `analysis/imports.py` | Language adapter | Python AST parsing; kept as is |
| `analysis/resolve.py` | Language adapter | Python resolution. `owners`, `irregular_kind` are generic and move out |
| `graph/model.py` | Minor refactor | Shape is generic; names and missing provenance are Python-flavored |
| `analysis/manifest.py`, `manifest_diff.py` | Minor refactor | Add v2 sections beside v1 |
| `analysis/pipeline.py` | Minor refactor | Calls the Python builder directly |
| `evidence/render.py`, `cli/main.py` | Minor refactor | New commands and wording |

No component needs a redesign. The traversal core never saw Python syntax.

## Python-specific assumptions found

1. `python_roots` and `external_imports` are top-level manifest fields.
2. `pipeline._load_side` calls `eligible_sources` and `build_snapshot` directly.
3. `ModuleNode.is_package` and edge kinds such as `package_init` are Python terms.
4. Only Python files are graph nodes. Every other owned file seeds its whole component.
5. `LIMITATIONS` and the renderer's "imports" wording assume Python.
6. The interpreter version is recorded globally.

## Other findings

- **Correctness.** `import pkg.ns` for a namespace subpackage added no edges;
  a mistyped root and a shared input with no checks were silent; check `args`
  outside `inputs` were not treated as inputs.
- **Determinism.** Sound. Digests change whenever semantics or limits change.
- **Security.** Git grafts were honored; a relative `PATH` entry was trusted.
- **Errors.** A missing blob surfaced as a generic `ValueError`.
- **Performance.** Full explanation paths make output quadratic on long chains.
- **Compatibility.** `Snapshot` and `Edge` are internal. The JSON report and
  manifest v1 are the external contracts.

## Plan

1. Add one `ArtifactAnalyzer` protocol and an explicit per-type registry.
2. Add classification of every tracked file.
3. Add manifest v2. v1 keeps its meaning.
4. Extend the report additively and keep `changesafety.analysis/v1`.
5. Fix the small defects above. Leave the quadratic explanations as debt,
   because changing their shape would break v1 consumers.

## Outcome

253 tests passed after refactoring.
No line of an existing test was changed or removed.

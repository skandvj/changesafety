# ADR 0006: Analyzer interface and registry

**Problem.** The pipeline called the Python builder directly, so a second
language would have meant editing the pipeline.

**Decision.** One `ArtifactAnalyzer` protocol with `select` (which blobs to
read) and `analyze` (return normalized nodes, edges, and gaps). Analyzers are
registered explicitly in `default_registry()` and chosen per artifact family
through the manifest's `analyzers` map. The registry stamps `name@version` on
every edge and rejects malformed output.

**Why.** Splitting blob selection from analysis keeps all I/O in the pipeline,
so analyzers stay pure and limits are enforced in one place.

**Alternatives.** Separate `DependencyResolver` and `TestDiscoveryProvider`
interfaces: rejected because resolution is language-specific and always paired
with parsing, and tests are mapped explicitly. Entry-point plugin discovery:
rejected because it runs arbitrary installed code.

**Trade-offs.** Adding an analyzer requires a code change. The Python adapter
still reads `python_roots` from the manifest, which the parser fills in for v2.

**Failure modes.** A faulty adapter can omit edges. The registry checks shape,
not completeness.

**Validation.** `tests/e2e/test_analyzer_contract.py` runs one suite against
Python and a toy adapter, mixes both in one repository, and checks that core
packages never import Python parsing.

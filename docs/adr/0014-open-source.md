# ADR 0014: Open-source publication

Status: accepted, 2026-12-29.

**Decision.** The source is published on GitHub under the Apache License 2.0.
Contributions arrive as pull requests under the same license.

**Why.** Apache 2.0 is permissive, includes an explicit patent grant, and
states the terms on which contributions are accepted.

**Alternatives.** MIT (shorter, no explicit patent terms). GPL-3.0 (requires
distributed derivatives to stay open source).

**Trade-offs.** Source install remains available. A PyPI release is planned,
so the `Private :: Do Not Upload` classifier is removed.

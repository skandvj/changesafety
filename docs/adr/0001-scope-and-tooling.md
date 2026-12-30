# ADR 0001: Scope and tooling

Status: implemented in R1A, 2026-12-29.

- Python is pinned to 3.13 because both accepted syntax and the stdlib module
  list depend on the interpreter. The minor version is part of each digest.
- PyYAML is the only runtime dependency. Dataclasses and `argparse` cover the rest.
- Only `analyze` exists. `init`, `plan`, `verify`, `report`, and `doctor` wait.
- Exit 0 means analysis completed, even with gaps. Unexpected exceptions exit 3
  so they cannot be mistaken for FAIL.
- `requirements-dev.lock` pins versions without hashes.

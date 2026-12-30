# ADR 0001: Tooling and command-line conventions

**Decision.**

- Python is pinned to 3.13 because both accepted syntax and the stdlib module
  list depend on the interpreter. The minor version is part of each digest.
- The core needs only PyYAML and pytest. Dataclasses and `argparse` cover the
  rest. Server dependencies are an optional extra.
- `analyze` exits 0 when analysis completes, even with gaps. Unexpected
  exceptions exit 3 so they cannot be mistaken for FAIL.
- `requirements-dev.lock` pins versions without hashes.

**Trade-offs.** Supporting one Python version keeps results reproducible and
excludes users on other versions.

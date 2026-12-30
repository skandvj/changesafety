# Changelog

Notable changes to ChangeSafety are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). While the version is
0.x, any minor release may include breaking changes.

## Unreleased

## 0.6.0 - 2026-12-29

First public release.

### Added

- Impact analysis between two Git commits, with an explanation path for each
  affected file and visible coverage gaps.
- Classification of all tracked files and declared dependencies between them
  (manifest v2).
- Deterministic verification plans, an approval file kept outside the
  repository, and detection of weakened required checks.
- Local pytest execution with PASS, FAIL, INCONCLUSIVE, and ERROR verdicts,
  JSON evidence, and JUnit output.
- Durable runs in PostgreSQL with an HTTP coordinator, leases, fencing tokens,
  and bounded retries.
- Remote workers over gRPC with connection pooling and server-side waiting.
- Optional work delivery through Redis Streams.
- FailSpec resilience checks in disposable Docker containers using Toxiproxy.

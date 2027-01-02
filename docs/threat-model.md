# Threat model

Repository content is treated as untrusted data. The local machine, Git
binary, and user account are trusted.

| Threat | Control |
|---|---|
| Code execution through source | `ast.parse` only |
| Code execution through YAML | Safe loader; tags, anchors, aliases rejected |
| Git hooks, filters, fsmonitor, diff drivers | Allowlisted plumbing commands, hardening flags, no checkout or status. `--worktree` reads files as data, hashes them with `--no-filters`, and writes a dangling commit without moving `HEAD` |
| Environment injection | Fresh environment for every Git call |
| Option injection through refs | Leading `-`, `:`, whitespace rejected; `--end-of-options` |
| Network access | Protocols disabled, lazy fetch off, partial clones rejected |
| Object substitution | Replace refs and grafts ignored |
| `git` planted in the working directory | Relative `PATH` entries ignored |
| Plugin loading | Analyzers and executors registered in code |
| Path escape | Traversal rejected; symlinks and gitlinks never followed |
| Resource exhaustion | Versioned limits in `limits.py`, Git timeout and output cap |
| Terminal spoofing | Control characters in paths rejected; other unprintable text escaped |

## Residual risk

- `ast.parse` and Git process hostile input in the user's account. There is no
  memory cap or sandbox.
- Many glob patterns combined with many files can be slow within the limits.
- Git still reads the repository's own config file, including `include` paths.
- A repository owned by another user is refused by Git's ownership check.

## Execution

Execution runs repository code **with the invoking user's privileges**. It is
not a sandbox. The boundary is the decision to trust a commit.

| Threat | Control |
|---|---|
| Self-approval through the manifest | Approval and state must be outside the repository |
| Swapped or revoked approval | Plan rebuilt at verify time |
| Argument injection | Allowlisted flags, relative targets, no shell |
| Leaked environment secrets | Minimal environment; pytest keeps absolute `PATH` entries so tests can find tools |
| Checkout filters and hooks | Blobs written directly; symlinks refused |
| Hung or runaway tests | Timeout, process-group kill, output cap |
| Tampered stored plan | Digest verified |
| Installed copy tested in place of the commit | Source roots first on the import path; outside copies block success |

Residual: executed tests can reach the network, read and write the user's
files including the approval file, forge their own results, and escape the
process group. Child processes that tests start can still import an installed
copy. `protected_ref` is only as trustworthy as the local refs. The
CI workflow pins actions to commit SHAs and uses no secrets.

## Test selection

The per-test recorder runs inside the pytest process, so tests can alter a
recording. In shadow mode a forged recording can change only the report. In
selected mode it can change which tests run. A missing or unreadable
recording runs every test. Recordings stay in the state directory.

## Recorded usage

The recorder runs inside the pytest process, so tests can alter or suppress
what it records. Recordings are capped at 50 MB, checked for shape, and
verified against their digest before reuse. The static fallback only parses
source. A forged recording can change the advisory prediction and nothing
else. The digest detects accidental damage. Anyone who can write to the state
directory can replace both the recording and its digest. Recording adds overhead that can cause a
timeout.

## Coordinator

The API binds to 127.0.0.1 and requires one shared bearer token. Anyone holding
the token can attest any commit, so use `protected_ref` trust when callers are
not the owner. Workers have full database access. There is no TLS, rate
limiting, or per-user authorization. Executed tests run as the same user and
could read the database socket or the server's environment.

## Remote workers

| Threat | Control |
|---|---|
| Worker credential used on the client API | Separate tokens |
| One worker acting for another | Per-worker session token; attempts checked against it |
| Eavesdropping off host | TLS required beyond loopback |
| Forged provenance | Coordinator fills identity fields from the plan |
| Unsupported SUCCESS | Case checks and recomputation from pytest events |
| Path traversal in uploads or source | Strict names; source paths validated; no links |
| Oversized input | Message, artifact, quota, and bundle limits |
| Reading other runs' source | Source served only for a live lease |

Residual risk: anyone with the enrollment token can register, claim any
capability, and receive source. A dishonest worker can invent passing
evidence. Session tokens do not expire and cannot be revoked individually.
Tests still run as the worker's user and could read its memory. Artifacts
backing evidence are kept forever.

## Redis

Only the coordinator connects to Redis. Stream entries carry identifiers and
optional trace context. They grant nothing, so forged entries can waste work
but cannot create a lease.
Use a private network or `rediss://` with authentication. The URL is read from
the environment and is not logged.

## FailSpec

Contracts cannot name hosts, commands, or images. Faults apply only to
containers created for that experiment. Containers drop capabilities, run as
nobody, and have no mounts or outside route. The executor process itself
controls Docker, which is root-equivalent on the host, so enable it only on
machines meant for that. Containers are not a boundary for hostile code.

## Telemetry

Telemetry is off unless the operator sets a destination. Exported data and
JSON logs contain identifiers, counts, and fixed values. Task IDs reveal check
names. Malformed trace context is ignored, and context from workers or Redis
cannot attach to another run's trace. Any client that can reach the API can
create spans with POST requests. Collector credentials come from the
environment and are not passed to test processes. `summary --coordinator`
sends its token over plain HTTP only to localhost and follows no redirects.

## Dashboard

The dashboard server holds the API token and sends only GET requests to the
coordinator, sends the token over plain HTTP only to localhost, follows no
redirects, and limits how long each request waits. It listens on localhost
and has no login, so any local user or program that can reach its port can
read runs and artifacts. Pages escape repository text, cannot be framed, and
download artifacts instead of showing them. The npm dependency tree is locked
in `dashboard/package-lock.json`.

# Dependencies and provenance

## Provenance

The code, tests, and documentation in this repository were written for this
project with the help of an AI coding assistant. The example repositories are
original synthetic fixtures. `src/changesafety/remote/worker_pb2*.py` is
generated from `worker.proto`.

## Python packages

pip installs these packages from PyPI. This repository does not bundle them.
Licenses are taken from package metadata. On 2026-12-30 PyPI listed no known
vulnerabilities for these versions. `python scripts/audit_deps.py` repeats
that check, and CI runs it on every push and pull request.

The core install needs only PyYAML and pytest. psycopg and psycopg-pool
(LGPL-3.0) are used only by the optional `server` extra. The OpenTelemetry
SDK and OTLP exporter are used only by the optional `telemetry` extra.

| Package | Version | License |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.9.0 | MIT |
| anyio | 4.17.0 | MIT |
| ast_serialize | 0.13.1 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| charset-normalizer | 3.5.3 | MIT |
| click | 8.5.1 | BSD-3-Clause |
| fastapi | 0.170.4 | MIT |
| googleapis-common-protos | 1.76.0 | Apache-2.0 |
| grpcio | 1.86.1 | Apache-2.0 |
| grpcio-tools | 1.86.1 | Apache-2.0 |
| h11 | 0.16.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.29.0 | BSD-3-Clause |
| hypothesis | 6.179.0 | MPL-2.0 |
| idna | 3.22 | BSD-3-Clause |
| iniconfig | 2.3.1 | MIT |
| librt | 0.17.0 | MIT |
| mypy | 2.5.0 | MIT |
| mypy_extensions | 1.2.0 | MIT |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| opentelemetry-exporter-http-transport | 0.67b2 | Apache-2.0 |
| opentelemetry-exporter-otlp-common | 0.67b2 | Apache-2.0 |
| opentelemetry-exporter-otlp-proto-common | 1.46.2 | Apache-2.0 |
| opentelemetry-exporter-otlp-proto-http | 1.46.2 | Apache-2.0 |
| opentelemetry-proto | 1.46.2 | Apache-2.0 |
| opentelemetry-sdk | 1.46.2 | Apache-2.0 |
| opentelemetry-semantic-conventions | 0.67b2 | Apache-2.0 |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |
| pathspec | 1.1.1 | MPL-2.0 |
| pluggy | 1.7.0 | MIT |
| protobuf | 7.37.1 | BSD-3-Clause |
| psycopg | 3.3.11 | LGPL-3.0-only |
| psycopg-binary | 3.3.11 | LGPL-3.0-only |
| psycopg-pool | 3.3.4 | LGPL-3.0-only |
| pydantic | 2.14.4 | MIT |
| pydantic_core | 2.50.5 | MIT |
| Pygments | 2.21.1 | BSD-2-Clause |
| pytest | 9.2.0 | MIT |
| PyYAML | 6.0.5 | MIT |
| redis | 8.2.1 | MIT |
| requests | 2.34.2 | Apache-2.0 |
| ruff | 0.17.8 | MIT |
| setuptools | 84.2.1 | MIT |
| sortedcontainers | 2.4.0 | Apache-2.0 |
| starlette | 1.11.2 | BSD-3-Clause |
| types-PyYAML | 6.0.12.20261229 | Apache-2.0 |
| typing-inspection | 0.4.5 | MIT |
| typing_extensions | 4.16.0 | PSF-2.0 |
| urllib3 | 2.8.1 | MIT |
| uvicorn | 0.58.0 | BSD-3-Clause |

## Dashboard packages

The optional dashboard installs npm packages from
`dashboard/package-lock.json`. They are not part of the Python package. On
2026-12-30 the lock file held 92 packages: 38 Apache-2.0, 35 MIT, 10
LGPL-3.0-or-later, 3 Apache-2.0 AND LGPL-3.0-or-later, 1 Apache-2.0 AND
LGPL-3.0-or-later AND MIT, 2 ISC, 1 BSD-3-Clause, 1 0BSD, and 1 CC-BY-4.0.
The packages with LGPL terms are prebuilt image libraries used by Next.js,
and they are installed only for the matching platform. `npm audit` reported no known
vulnerabilities.

## External tools

These run as separate programs and are not distributed here.

| Tool | Used for | License |
|---|---|---|
| Git | Reading commits | GPL-2.0 |
| PostgreSQL | Durable mode | PostgreSQL License |
| Redis | Optional delivery | Depends on the version you install |
| Docker | Resilience checks | Apache-2.0 (Docker Engine) |
| Node.js and npm | Optional dashboard | MIT and Artistic-2.0 |

## Container images

`changesafety failspec pull` downloads these from their public registries.

| Image | License of the main component |
|---|---|
| `ghcr.io/shopify/toxiproxy:2.12.0` | MIT |
| `python:3.13-alpine` | PSF-2.0 |
| `redis:7-alpine` (7.4.9) | RSALv2 or SSPLv1 |

Each image also contains operating system packages under their own licenses.

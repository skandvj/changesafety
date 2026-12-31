# Architecture

ChangeSafety has three layers. The analysis and planning core is shared by
every mode. Checks then run either inside one local process or through a
coordinator that hands them to workers.

```mermaid
flowchart LR
  G[(Git commits)] --> AN[Analysis]
  AN --> PL[Planning]
  AP[(Approval file)] --> PL
  PL --> L[Local runner]
  PL --> CO[Coordinator]
  CO --> W[Workers]
  L --> X[pytest and FailSpec executors]
  W --> X
  X --> V[Verdict and evidence]
```

## Local mode

```mermaid
flowchart TD
  G[Git adapter] --> P[Pipeline]
  P --> M[Manifest v1/v2]
  P --> C[Classifier]
  P --> REG[Analyzer registry]
  REG --> PY[Python adapter]
  P --> I[Impact search]
  P --> A[Analysis report]
  A --> PL[Planner]
  AP[(Approval file outside repo)] --> PL
  PL --> S[(Local store)]
  S --> RUN[Runner]
  RUN --> X[pytest executor]
  RUN --> F[FailSpec executor]
  RUN --> V[Verdict]
  V --> S
```

`planning/` and `policy/` are pure. Only `executors/` runs repository code.
The same planner, executors, and verdict logic serve every mode.

### Data flow

```mermaid
sequenceDiagram
  participant U as User/CI
  participant CLI
  participant PL as Planner
  participant R as Runner
  participant E as Executor
  U->>CLI: plan --base --head --approval
  CLI->>PL: analyze + build plan
  PL-->>U: plan_id (NO_VERDICT)
  U->>CLI: verify --plan --trust-head
  CLI->>R: verify
  R->>PL: rebuild and compare plan_id
  loop each task in topological order
    R->>E: TaskSpec + fresh checkout
    E-->>R: ExecutionResult
  end
  R-->>U: run record, JUnit, exit code
```

## Analysis and planning cost

### Impact search

Each component has two states. *Touched* can trigger declared dependents.
*Whole* also affects every member. Membership steps cost zero, so one layered
breadth-first search reaches the fixpoint and gives shortest explanations.

### Complexity

| Step | Cost |
|---|---|
| Classification and ownership | O(F x P) for F files and P patterns |
| Python resolution | O(imports x dotted depth) |
| Search | O(V + E + C) |
| Explanations | O(affected x path length) |
| Task ordering | O((T + D) log T) |
| Execution | One fresh checkout per task |

Plans, tasks, attempts, and results are plain serializable records with
stable IDs. See [contracts](contracts.md).

## Test selection

Local runs record a pytest full suite. Later runs choose tests from that
recording and the committed change. Shadow mode still runs every test.
Selected mode is opt-in. See [ADR 0019](adr/0019-test-selection.md).

## Recorded usage

In local shadow runs, an optional pytest plugin records which files each test
file uses. After the verdict is computed, the runner compares the full suite
with a prediction based on an earlier recording and attaches the result to
the run record. See [ADR 0018](adr/0018-recorded-usage.md).

```mermaid
flowchart LR
  X[Full suite] --> U[Usage recorder]
  U --> N[(usage.json)]
  O[(Earlier recording)] --> P[planning/usage]
  F[Static fallback] --> P
  P --> C[Compare]
  X --> C
  C --> R[Advisory section of the run]
```

## Coordinator and local workers

The coordinator stores runs in PostgreSQL. Several workers on the same machine
can claim tasks in parallel, and unfinished work survives a restart.

```mermaid
flowchart LR
  C[Client] -->|HTTP| API[FastAPI coordinator]
  API --> DB[(PostgreSQL)]
  W1[Worker] -->|claim / heartbeat / complete| DB
  W2[Worker] --> DB
  W1 --> FS[(Artifact directory)]
  W2 --> FS
```

```mermaid
stateDiagram-v2
  BLOCKED --> READY
  BLOCKED --> SKIPPED
  READY --> LEASED
  LEASED --> RUNNING
  RUNNING --> Done
  RUNNING --> RETRY_WAIT: infra failure or expiry
  LEASED --> RETRY_WAIT: expiry
  RETRY_WAIT --> READY
```

## Remote workers

Remote workers talk only to the coordinator. They need no database access,
repository checkout, or approval file.

```mermaid
flowchart LR
  C[Client] -->|HTTP| CO[Coordinator]
  W1[Remote worker] -->|gRPC| CO
  W2[Remote worker] -->|gRPC| CO
  CO --> DB[(PostgreSQL)]
  CO --> G[(Git repository)]
  CO --> FS[(Artifacts)]
```

```mermaid
sequenceDiagram
  participant W as Worker
  participant C as Coordinator
  W->>C: RegisterWorker(capabilities)
  C-->>W: session token
  W->>C: AcquireTask(request_id)
  C-->>W: lease, fencing token, task, source digest
  W->>C: FetchSource
  loop every third of a lease
    W->>C: RenewLease
  end
  W->>C: UploadArtifact
  W->>C: CompleteAttempt
  C-->>W: ACCEPTED
```

## Work delivery

By default the coordinator holds an idle worker's request and wakes it when
work becomes ready in the same process. Redis Streams is an optional
alternative for delivering those wake-ups.

```mermaid
flowchart LR
  W[Remote worker] -->|gRPC AcquireTask| CO[Coordinator]
  CO -->|task + outbox row| DB[(PostgreSQL)]
  CO -->|publish and consume hints| R[(Redis Stream)]
```

## FailSpec

FailSpec is an executor that runs a service in disposable containers and
disturbs one of its dependencies.

```mermaid
flowchart LR
  E[FailSpec executor] -->|Docker CLI| M[Fixture manager]
  E -->|127.0.0.1| T[Toxiproxy]
  subgraph Internal network
    A[Application] --> T
    T --> C[(cache)]
    T --> S[(store)]
  end
```

## Observability

Every layer reports through the `telemetry` facade. When enabled, an
OpenTelemetry backend exports spans and metrics in the background. The
coordinator emits its events after the database transaction commits. See
[ADR 0015](adr/0015-observability.md).

## Dashboard

The optional dashboard renders pages on a local Next.js server. That server
reads the coordinator's API with the token and passes artifacts through. See
[ADR 0016](adr/0016-dashboard-and-setup.md).

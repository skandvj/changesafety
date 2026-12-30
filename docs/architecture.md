# Architecture

## Before (R1A)

```mermaid
flowchart LR
  G[Git adapter] --> P[Pipeline]
  P --> M[Manifest v1]
  P --> R[Python resolver + AST]
  P --> I[Impact search]
  P --> O[Report]
```

## After (R1B)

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
  RUN --> V[Verdict]
  V --> S
```

`planning/` and `policy/` are pure. Only `executors/` runs repository code.

## Data flow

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

## Impact search

Each component has two states. *Touched* can trigger declared dependents.
*Whole* also affects every member. Membership steps cost zero, so one layered
breadth-first search reaches the fixpoint and gives shortest explanations.

## Complexity

| Step | Cost |
|---|---|
| Classification and ownership | O(F x P) for F files and P patterns |
| Python resolution | O(imports x dotted depth) |
| Search | O(V + E + C) |
| Explanations | O(affected x path length) |
| Task ordering | O((T + D) log T) |
| Execution | One checkout and one subprocess per task |

## Evolution toward R2

Plans, tasks, attempts, and results are already plain serializable records
with stable IDs. A coordinator can store them in PostgreSQL, add lease and
fencing columns to tasks, and call the same `evaluate` function. See
`docs/contracts.md`.

## R2 coordinator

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

## R3A remote workers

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

## R3B optional Redis delivery

```mermaid
flowchart LR
  W[Remote worker] -->|gRPC AcquireTask| CO[Coordinator]
  CO -->|task + outbox row| DB[(PostgreSQL)]
  CO -->|publish and consume hints| R[(Redis Stream)]
```

## R4A FailSpec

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

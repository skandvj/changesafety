# Graph semantics

**A depends on B** means a change to B may affect A. Edges are stored as
`source` (A) -> `target` (B).

```mermaid
flowchart LR
  B[B changed] --> A[A depends on B]
  A --> C[C depends on A]
```

<figure class="dag-walk">
  <figcaption>Same rule on the greenhouse example</figcaption>
  <ol>
    <li>
      <span>01</span>
      <div>
        <strong>Edges come from imports</strong>
        <p><code>schedule.py</code> imports <code>soil.py</code>. <code>irrigation.py</code> imports <code>schedule.py</code>.</p>
      </div>
    </li>
    <li>
      <span>02</span>
      <div>
        <strong>Impact walks backward</strong>
        <p>A change to <code>soil.py</code> reaches schedule, then irrigation. Units and alerts stay out.</p>
        <div class="dag-chain">
          <b class="hit">soil.py</b>
          <i>imported by</i>
          <b class="hit">schedule.py</b>
          <i>imported by</i>
          <b class="hit">irrigation.py</b>
          <b class="off">units.py</b>
          <b class="off">alerts.py</b>
        </div>
      </div>
    </li>
    <li>
      <span>03</span>
      <div>
        <strong>Checks follow affected components</strong>
        <p>The planner selects checks for soil, schedule, and irrigation. Other checks stay off the change path.</p>
        <div class="dag-picks">
          <span class="on">soil-unit</span>
          <span class="on">schedule-unit</span>
          <span class="on">irrigation-unit</span>
          <span class="on">irrigation-integration</span>
          <span class="off">units-unit</span>
          <span class="off">alerts-unit</span>
        </div>
      </div>
    </li>
  </ol>
</figure>

## Relationship families

| Family | Example | Where | Propagates impact |
|---|---|---|---|
| Dependency | `IMPORTS`, `DEPENDS_ON`, `SOURCES`, `INVOKES`, `USES_SCHEMA` | `Snapshot.edges` | Yes, backward |
| Ownership | component owns artifact | `components` on nodes | Projects to the component; see below |
| Validation | check validates component | `Component.checks` | No |
| Prerequisite | task runs after task | `Task.depends_on` | No |

Ownership, validation, and prerequisites stay in their own structures so they
cannot leak into traversal.

## Nodes

Artifact nodes are keyed by repository path within a commit. External
dependencies are recorded as evidence and are not nodes. Components exist in
the impact search. Repository and commit identity live once in the report
header rather than on every artifact.

## Provenance

Each edge has `relation`, `kind` (adapter detail), `line` (0 if none),
`statement`, `context`, `resolution`, and `analyzer`.
`resolution` is `static` or `declared` today. `inferred`, `observed`, and
`unresolved` are reserved. Unresolved relationships are reported as gaps.
[Recorded usage](usage-recording.md) is kept outside this graph.

## Propagation

Search runs over the union of base and head edges.

- A changed node affects its transitive dependents.
- An affected node marks its components affected, leaving siblings alone.
- A declared component dependency affects every node of the dependent component.
- A changed owned file that is not a node affects its whole component.
- Adding or removing a declared artifact dependency affects the dependent.

## Artifact support

`analyzed`, `declared`, `input`, `documentation`, `manifest`, `unsupported`,
and `out_of_scope` (manifest v1 only).

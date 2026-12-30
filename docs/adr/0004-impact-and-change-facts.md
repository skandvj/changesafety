# ADR 0004: Impact and change facts

1. Both manifests classify every changed file. Ownership is judged against the
   manifest of each side where the file exists.
2. A changed non-module file owned by a component affects the whole component.
3. A changed check input proposes that check. It does not mark the owning
   component or its modules affected.
4. `full_suite.inputs` is recorded but does not confer ownership. Otherwise a
   broad pattern such as `tests/**` would hide unmapped files.
5. Prerequisites of proposed checks are proposed too. Cycles among checks are
   tolerated in analysis and rejected in planning.
6. Manifest changes: a component entry affects that component, a declared
   dependency affects its dependent, and a check entry proposes that check.
   Changes to roots, external imports, or shared inputs are gaps. Changes to
   ignores, `full_suite`, and `policy` are only listed.
7. An ignore request is marked as a candidate only for unclaimed, non-executable
   documentation outside test and config directories. The file is still an
   `unowned_path` gap in analysis. Planning clears it only if the approval
   file allows that path.
8. A missing manifest in either commit is a configuration error.
9. The search is a single breadth-first pass with zero-cost membership steps
   (see `docs/architecture.md`).

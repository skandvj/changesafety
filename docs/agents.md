# Guide for agents using ChangeSafety

This page is for a coding agent, or a person driving one, that needs to
verify a change. People changing ChangeSafety itself should read
[`AGENTS.md`](../AGENTS.md).

## Everyday loop

1. Keep the approval file outside the repository.
2. If the files are not committed yet, add `--worktree`.
3. Ask for JSON.
4. Read `verdict`, `reasons`, and `next`. Do not scrape the human text.

```sh
changesafety check --approval ../approval.yaml --json
changesafety check --approval ../approval.yaml --worktree --json
```

`--worktree` snapshots the current working tree into a dangling commit.
It does not move `HEAD`. The report says `source: worktree`. That local
result is not a CI verdict. After the commit exists, run `check` again
without `--worktree`.

Default `check` and CI still read committed Git objects only. Uncommitted
edits are ignored unless `--worktree` is set.

## JSON fields an agent should use

| Field | Meaning |
|---|---|
| `verdict` | `PASS`, `FAIL`, `INCONCLUSIVE`, or `ERROR` |
| `reasons` | Failed or blocked tasks, with the outcome and reason |
| `next` | The next action: fix, repair evidence, commit, or stop |
| `changed_files` | Paths in the compared change |
| `selected_tests` | Tests the selector would choose, when a recording exists |
| `shadow` | Failures a skip would have missed, while the full suite still ran |
| `source` | `commit` or `worktree` |

Exit codes stay: 0 pass, 1 fail, 2 inconclusive, 3 error, 4 invalid input.

Progress lines go to stderr. JSON stays on stdout.

## What not to do

- Do not treat a `--worktree` pass as merge evidence.
- Do not put the approval file inside the repository.
- Do not skip the full suite unless the approval file says
  `test_selection: selected` and you accept that a missed test can hide a
  failure.
- Do not send the repository to a model to get a verdict. Analysis stays
  local and deterministic.

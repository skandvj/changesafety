# ADR 0002: Git access

- `--repo` must be a repository root or bare repository. Parent directories
  are not searched.
- Refs containing `:` or `\` are rejected, which excludes `rev:path` and
  message search.
- Tracked paths that are not UTF-8, contain control characters, or contain
  empty, `.`, `..`, or `.git` segments are input errors.
- Partial clones are rejected. Shallow clones work and are flagged.
- Repository identity is the set of root commits reachable from head, so the
  report does not depend on where the clone lives. Unrelated forks of the same
  root share this identity.
- The uncommitted-content notice goes to stderr for both output formats.
- `--worktree` is opt-in. It snapshots the working tree into a dangling
  commit and never moves `HEAD`. Default analysis still ignores uncommitted
  files.

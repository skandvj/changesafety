# Reference

## Manifest

`changesafety.yaml` must exist in both commits. Start from
`examples/minimal/changesafety.yaml`; a larger example is
`examples/synthetic_python_repo/changesafety.yaml`. Unknown fields, duplicate
keys or entries, YAML anchors, aliases, and tags are rejected.

| Field | Required | Meaning |
|---|---|---|
| `version` | yes | `1` or `2` |
| `python_roots` | v1 | Non-overlapping source directories; `.` is the repository root. pytest imports from them first |
| `components.<id>.paths`, `.checks` | yes | Owned paths and mapped check IDs. Either list may be empty |
| `checks.<id>` | yes | `executor`, `args`, `inputs`, `timeout_seconds`, `required`; optional `depends_on`, `label` |
| `external_imports` | no | Third-party import names or dotted prefixes |
| `ignored_paths` | no | Ignore requests. Honored only for documentation approved in `ignored_docs` |
| `shared_inputs` | no | List of `{paths, checks}`; omitting `checks` means all checks |
| `component_dependencies` | no | List of `{dependent, target}` |
| `full_suite` | no | `executor`, `args`, `inputs`, `timeout_seconds`, optional `covers_checks` |
| `policy` | no | String map. Recorded but has no effect on behavior |

A path may belong to several components. Analysis only records check arguments;
`verify` runs them after approval.

### Version 2

`python_roots` and `external_imports` move to
`analyzers.<name>.{roots, external_imports}`. See `examples/polyglot_repo`.

| Field | Meaning |
|---|---|
| `artifacts` | Ordered rules `{paths, type?, language?, coverage?: declared}`; first match wins |
| `artifact_dependencies` | `{dependent, target, relation?}` with exact paths |
| `checks.<id>.environment` | Declared requirements |

### Globs

Matching is case-sensitive against the whole path. `*` and `?` stay inside one
segment. `**` as a whole segment matches zero or more segments, except that a
trailing `dir/**` matches only what is below `dir`. Brackets, braces, `!`, and
backslashes are rejected.

## Report (`changesafety.analysis/v1`)

| Key | Contents |
|---|---|
| `verdict` | Always `NO_VERDICT` |
| `analyzer` | Version, Python minor version, limits |
| `repository` | Root commits reachable from head; whether the clone is shallow |
| `comparison` | Mode, and for each side the commit, manifest and graph digests, counts |
| `changed_files` | Status, object IDs, owners, matched inputs, ignore request |
| `manifest_changes` | Added, removed, and modified entries with old and new values |
| `edge_changes` | Module dependencies added or removed |
| `affected_modules`, `affected_components` | Distance, seed, and explanation path with source evidence |
| `proposed_checks` | Checks implicated by the change, with reasons and per-side definitions |
| `coverage` | `UNKNOWN` or `NO_GAPS_DETECTED`, plus every gap |
| `limitations` | Fixed statements about what analysis cannot see |
| `report_digest` | SHA-256 of the canonical JSON of all fields above |
| `graphs` | Optional, includes the artifact inventory; excluded from `report_digest` |

`sides` and `present_in` say whether a fact holds in `base`, `head`, or both.

### Proposed check reasons

`component_affected`, `input_changed`, `shared_input_changed`,
`definition_changed`, `prerequisite_of`.

### Gap kinds

| Kind | Cause |
|---|---|
| `unresolved_import` | Import is not local, a sibling module, stdlib, or declared external |
| `ambiguous_module`, `ambiguous_import` | A module name has conflicting definitions |
| `invalid_relative_import` | Relative import leaves the top-level package |
| `unimportable_path` | File path is not a valid module name |
| `dynamic_import` | A listed dynamic mechanism is used |
| `parse_error`, `oversized_source` | Source could not be parsed |
| `symlink`, `gitlink`, `unsupported_mode` | Irregular entry in source roots, or changed elsewhere |
| `unowned_path` | Changed file has no component, check input, or shared input |
| `component_without_checks` | An affected component maps no checks |
| `global_manifest_change` | `python_roots`, `external_imports`, or `shared_inputs` changed |
| `empty_source_root` | A configured root holds no Python files |
| `unsupported_artifact` | (v2) No analyzer or declared coverage |
| `dangling_dependency` | (v2) A declared endpoint is absent |

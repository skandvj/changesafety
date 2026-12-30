"""Language-neutral ownership helpers."""

from changesafety.analysis.manifest import Manifest
from changesafety.analysis.paths import matches
from changesafety.git.adapter import GITLINK_MODE, SYMLINK_MODE, TreeEntry


def owners(manifest: Manifest, path: str) -> tuple[str, ...]:
    return tuple(
        cid for cid, c in manifest.components.items() if any(matches(p, path) for p in c.paths)
    )


def irregular_kind(entry: TreeEntry) -> str:
    return {SYMLINK_MODE: "symlink", GITLINK_MODE: "gitlink"}.get(entry.mode, "unsupported_mode")


def input_patterns(manifest: Manifest) -> tuple[str, ...]:
    pats = {p for c in manifest.checks.values() for p in c.inputs}
    pats |= {p for s in manifest.shared_inputs for p in s.paths}
    return tuple(sorted(pats))

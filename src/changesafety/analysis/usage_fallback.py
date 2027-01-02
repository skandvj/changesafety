"""Static Python dependencies that include test files outside the source roots.

Used only as a fallback for recorded usage. Nothing here is executed.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from changesafety.analysis.imports import ParseFailure, parse_source
from changesafety.analysis.manifest import Manifest
from changesafety.analysis.resolve import _build_table, _qualify, _Resolver, source_root
from changesafety.git.adapter import TreeEntry
from changesafety.graph.model import Gap
from changesafety.limits import DEFAULT_LIMITS

CONFIG_NAMES = frozenset({"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml",
                          "pyproject.toml", "tox.ini", "setup.cfg", "setup.py"})  # fmt: skip


@dataclass(frozen=True)
class StaticLinks:
    dependents: dict[str, frozenset[str]]  # file -> files that statically depend on it
    known: frozenset[str]  # files that were parsed


def is_source(path: str) -> bool:
    return path.endswith(".py")


def is_config(path: str) -> bool:
    return path.rpartition("/")[2] in CONFIG_NAMES


def scope_of(path: str) -> str | None:
    """Directory whose tests a shared test-setup file affects ("" is everything)."""
    folder, _, name = path.rpartition("/")
    if name != "conftest.py":
        return None
    return folder + "/" if folder else ""


def _test_name(path: str, tree: Mapping[str, TreeEntry]) -> tuple[str, str] | None:
    """(import directory, module name) as pytest's default import mode derives them."""
    parts = path.split("/")
    i = len(parts) - 1
    while i > 0 and "/".join([*parts[:i], "__init__.py"]) in tree:
        i -= 1
    q = _qualify("/".join(parts[i:]))
    return ("/".join(parts[:i]) or ".", q[0]) if q else None


def wanted(tree: Mapping[str, TreeEntry], manifest: Manifest, tests: Iterable[str]) -> list[str]:
    folders = {t.rpartition("/")[0] for t in tests}
    tops = {f.split("/")[0] for f in folders}
    out = []
    for p, e in sorted(tree.items()):
        if not (e.is_regular and is_source(p)) or e.size > DEFAULT_LIMITS.max_source_bytes:
            continue
        if (
            source_root(manifest, p)
            or p.rpartition("/")[0] in folders
            or ("/" in p and p.split("/")[0] in tops)
        ):
            out.append(p)
    return out


def static_links(
    manifest: Manifest, tree: Mapping[str, TreeEntry], blobs: Mapping[str, bytes],
    paths: Iterable[str],
) -> StaticLinks:  # fmt: skip
    located: list[tuple[str, str, str, bool]] = []
    outside: dict[str, tuple[str, bool]] = {}
    taken: set[str] = set()
    paths = list(paths)
    for p in paths:
        found = source_root(manifest, p)
        if found and (q := _qualify(found[1])):
            located.append((p, found[0], *q))
            taken.add(q[0].split(".")[0])
    for p in paths:
        if source_root(manifest, p) or not (named := _test_name(p, tree)):
            continue
        outside[p] = (named[1], p.endswith("/__init__.py") or p == "__init__.py")
    # `from tests.helpers import x` works from the repository root in either layout.
    by_name: dict[str, str] = {}
    for p, (name, _) in outside.items():
        by_name.setdefault(name, p)
        if q := _qualify(p):
            by_name.setdefault(q[0], p)

    gaps: set[Gap] = set()
    resolver = _Resolver(_build_table(located, gaps), manifest.external_imports, located)
    deps: dict[str, set[str]] = defaultdict(set)
    known = set()
    for p, name, is_pkg in [(p, n, k) for p, _, n, k in located] + [
        (p, n, k) for p, (n, k) in outside.items()
    ]:
        try:
            src = parse_source(blobs[tree[p].oid])
        except ParseFailure:
            continue
        known.add(p)
        if p not in outside:
            resolver.own_parents(p, name)
        for imp in src.imports:
            target = imp.module
            if p in outside and imp.level:
                base = name.split(".") if is_pkg else name.split(".")[:-1]
                base = base[: max(0, len(base) - imp.level + 1)]
                target = ".".join(base + ([imp.module] if imp.module else []))
            elif target.split(".")[0] in taken or (imp.level and p not in outside):
                resolver.resolve(p, name, is_pkg, imp)
                continue
            parts = target.split(".")
            cands = [".".join(parts[:i]) for i in range(1, len(parts) + 1)]
            for cand in [*cands, *(f"{target}.{n}" if target else n for n in imp.names)]:
                if (hit := by_name.get(cand)) and hit != p:
                    deps[hit].add(p)
    for e in resolver.edges:
        deps[e.target].add(e.source)
    return StaticLinks({k: frozenset(v) for k, v in deps.items()}, frozenset(known))

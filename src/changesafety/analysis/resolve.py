"""Map files to qualified module names and resolve raw imports into edges."""

import sys
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from changesafety.analysis.imports import ParseFailure, RawImport, parse_source
from changesafety.analysis.manifest import Manifest, is_identifier
from changesafety.analysis.ownership import irregular_kind, owners
from changesafety.analysis.paths import under
from changesafety.git.adapter import TreeEntry
from changesafety.graph.model import Edge, ExternalImport, Gap, ModuleNode, Snapshot
from changesafety.limits import DEFAULT_LIMITS, Limits

STDLIB = frozenset(sys.stdlib_module_names)


def source_root(manifest: Manifest, path: str) -> tuple[str, str] | None:
    for root in manifest.python_roots:
        rel = under(root, path)
        if rel is not None:
            return root, rel
    return None


def eligible_sources(manifest: Manifest, tree: Mapping[str, TreeEntry]) -> list[TreeEntry]:
    return [
        e
        for path, e in sorted(tree.items())
        if e.is_regular and path.endswith(".py") and source_root(manifest, path)
    ]


@dataclass
class _Entry:
    """One qualified name in the module table."""

    roots: set[str] = field(default_factory=set)
    files: list[str] = field(default_factory=list)  # more than one => ambiguous
    has_children: bool = False
    is_init: bool = False
    ambiguous: bool = False

    @property
    def path(self) -> str | None:
        return self.files[0] if self.files and not self.ambiguous else None

    @property
    def is_package(self) -> bool:
        return self.is_init or not self.files


def _prefixes(name: str) -> list[str]:
    parts = name.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _qualify(rel: str) -> tuple[str, bool] | None:
    # The Python parser NFKC-normalizes identifiers, so normalize file names too.
    parts = unicodedata.normalize("NFKC", rel[: -len(".py")]).split("/")
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts.pop()
    if not parts or not all(is_identifier(p) for p in parts):
        return None
    return ".".join(parts), is_pkg


def module_names(roots: Iterable[str], paths: Iterable[str]) -> tuple[set[str], set[str]]:
    """Names that `paths` define under `roots`: file-backed modules, then namespaces."""
    roots = tuple(roots)
    files: set[str] = set()
    parents: set[str] = set()
    for path in paths:
        if not path.endswith(".py"):
            continue
        for root in roots:
            rel = under(root, path)
            if rel is not None and (q := _qualify(rel)) is not None:
                files.add(q[0])
                parents.update(_prefixes(q[0])[:-1])
    return files, parents - files


def _build_table(
    located: Iterable[tuple[str, str, str, bool]], gaps: set[Gap]
) -> dict[str, _Entry]:
    table: dict[str, _Entry] = defaultdict(_Entry)
    for path, root, name, is_pkg in located:
        entry = table[name]
        entry.roots.add(root)
        entry.files.append(path)
        entry.is_init = entry.is_init or is_pkg
        for parent in _prefixes(name)[:-1]:
            table[parent].roots.add(root)
            table[parent].has_children = True
    for name in sorted(table):  # parents sort before children
        entry = table[name]
        up = table.get(name.rpartition(".")[0])
        reason = None
        if len(entry.files) > 1 or len(entry.roots) > 1:
            reason = f"module {name!r} is defined more than once"
            if len(entry.roots) > 1:
                reason += f" across roots {', '.join(sorted(entry.roots))}"
        elif entry.has_children and not entry.is_package:
            reason = f"{name!r} is both a module file and a directory"
        elif up is not None and up.ambiguous:
            entry.ambiguous = True
            continue
        if reason:
            entry.ambiguous = True
            where = sorted(entry.files) or [name]
            gaps.add(Gap("ambiguous_module", where[0], 0, reason))
    return dict(table)


class _Resolver:
    def __init__(
        self,
        table: dict[str, _Entry],
        externals: tuple[str, ...],
        located: Iterable[tuple[str, str, str, bool]] = (),
    ) -> None:
        self.table = table
        self.externals = externals
        self.children: dict[str, list[str]] = defaultdict(list)
        for name in sorted(table):
            parent, _, _ = name.rpartition(".")
            if parent:
                self.children[parent].append(name)
        # Script and plugin directories are often placed on sys.path, so
        # `import sel_core` can mean the sibling file rather than a package.
        self.siblings: dict[str, dict[str, str]] = defaultdict(dict)
        for path, _root, name, _is_pkg in located:
            directory = path.rsplit("/", 1)[0] if "/" in path else ""
            self.siblings[directory][name.rsplit(".", 1)[-1]] = name
        self.edges: set[Edge] = set()
        self.external: set[ExternalImport] = set()
        self.gaps: set[Gap] = set()

    def _origin(self, name: str) -> str | None:
        if name.split(".")[0] in STDLIB:
            return "stdlib"
        if any(name == e or name.startswith(e + ".") for e in self.externals):
            return "declared"
        return None

    def _gap(self, src: str, imp: RawImport, kind: str, detail: str) -> None:
        self.gaps.add(Gap(kind, src, imp.line, detail))

    def _edge(self, src: str, target: str, kind: str, imp: RawImport, stmt: str) -> None:
        path = self.table[target].path
        if path is not None and path != src:
            self.edges.add(Edge(src, path, kind, imp.line, stmt, imp.context, imp.conditional))

    def _child_edges(self, src: str, child: str, kind: str, imp: RawImport, stmt: str) -> None:
        todo = [child]
        while todo:
            name = todo.pop()
            if self.table[name].files:
                self._edge(src, name, kind, imp, stmt)
            else:  # a namespace subpackage has no file; depend on its contents
                todo.extend(self.children.get(name, ()))

    def own_parents(self, src: str, name: str) -> None:
        for parent in _prefixes(name)[:-1]:
            path = self.table[parent].path
            if path is not None:
                self.edges.add(Edge(src, path, "package_init", 0, f"implicit parent {parent}"))

    def resolve(self, src: str, name: str, is_pkg: bool, imp: RawImport) -> None:
        if imp.form == "import":
            stmt, target = f"import {imp.module}", imp.module
        else:
            stmt = f"from {'.' * imp.level}{imp.module} import {', '.join(imp.names)}"
            target = imp.module
            if imp.level:
                package = name.split(".") if is_pkg else name.split(".")[:-1]
                if not name or imp.level > len(package):
                    self._gap(
                        src, imp, "invalid_relative_import", f"{stmt}: beyond top-level package"
                    )
                    return
                base = package[: len(package) - imp.level + 1]
                target = ".".join(base + ([imp.module] if imp.module else []))

        if not imp.level and target.split(".")[0] not in self.table:
            sibling = self._sibling(src, target)
            if sibling is not None:
                target = sibling
        if target.split(".")[0] not in self.table:
            self._external(src, imp, target)
            return

        chain = _prefixes(target)
        for prefix in chain:
            entry = self.table.get(prefix)
            if entry is None:
                self._gap(src, imp, "unresolved_import", f"{stmt}: no local module {prefix!r}")
                return
            if entry.ambiguous:
                self._gap(src, imp, "ambiguous_import", f"{stmt}: {prefix!r} is ambiguous")
                return
        for parent in chain[:-1]:
            self._edge(src, parent, "package_init", imp, stmt)
        self._edge(src, target, "import" if imp.form == "import" else "from_import", imp, stmt)
        if imp.form == "import":
            if not self.table[target].files:
                self._child_edges(src, target, "submodule", imp, stmt)
            return

        entry = self.table[target]
        for item in imp.names:
            if item == "*":
                # __all__ may name any direct submodule, so include them all.
                for child_name in self.children.get(target, ()):
                    self._child_edges(src, child_name, "star_submodule", imp, stmt)
                continue
            child_name = f"{target}.{item}"
            child = self.table.get(child_name)
            if child is not None:
                if child.ambiguous:
                    self._gap(src, imp, "ambiguous_import", f"{stmt}: {child_name!r} is ambiguous")
                else:
                    self._child_edges(src, child_name, "submodule", imp, stmt)
            elif not entry.files:
                self._gap(
                    src, imp, "unresolved_import",
                    f"{stmt}: namespace package {target!r} has no submodule {item!r}",
                )  # fmt: skip

    def _sibling(self, src: str, target: str) -> str | None:
        directory = src.rsplit("/", 1)[0] if "/" in src else ""
        top, _, rest = target.partition(".")
        name = self.siblings.get(directory, {}).get(top)
        if name is None:
            return None
        return f"{name}.{rest}" if rest else name

    def _external(self, src: str, imp: RawImport, target: str) -> None:
        origin = self._origin(target)
        if origin:
            self.external.add(ExternalImport(src, target, origin, imp.line, imp.conditional))
            return
        # `from google import cloud` with declared prefix `google.cloud`.
        for item in imp.names or ("",):
            full = f"{target}.{item}" if item else target
            origin = self._origin(full) if item and item != "*" else None
            if origin:
                self.external.add(ExternalImport(src, full, origin, imp.line, imp.conditional))
            else:
                self._gap(
                    src, imp, "unresolved_import",
                    f"{full!r} is not local, stdlib, or a declared external import",
                )  # fmt: skip


def build_snapshot(
    manifest: Manifest,
    tree: Mapping[str, TreeEntry],
    blobs: Mapping[str, bytes],
    limits: Limits = DEFAULT_LIMITS,
) -> Snapshot:
    gaps: set[Gap] = set()
    for path, entry in tree.items():
        if entry.is_regular:
            continue
        blocks_root = any(r == path or under(path, r) is not None for r in manifest.python_roots)
        if blocks_root or source_root(manifest, path):
            kind = irregular_kind(entry)
            gaps.add(Gap(kind, path, 0, f"tracked {kind} in source roots is not followed"))

    blocked = bool(gaps)
    sources = eligible_sources(manifest, tree)
    for root in manifest.python_roots:
        if not blocked and not any(under(root, e.path) is not None for e in sources):
            gaps.add(Gap("empty_source_root", root, 0, "no Python sources under this root"))

    located: list[tuple[str, str, str, bool]] = []
    unimportable: list[str] = []
    for entry in sources:
        found = source_root(manifest, entry.path)
        assert found is not None
        root, rel = found
        q = _qualify(rel)
        if q is None:
            unimportable.append(entry.path)
            gaps.add(Gap("unimportable_path", entry.path, 0, "path is not a valid module name"))
        else:
            located.append((entry.path, root, *q))

    table = _build_table(located, gaps)
    resolver = _Resolver(table, manifest.external_imports, located)
    nodes: list[ModuleNode] = []
    for path, _, name, is_pkg in located + [(p, "", "", False) for p in unimportable]:
        entry = tree[path]
        if name:
            resolver.own_parents(path, name)
        parsed = False
        if entry.size > limits.max_source_bytes:
            gaps.add(Gap("oversized_source", path, 0, f"exceeds {limits.max_source_bytes} bytes"))
        else:
            try:
                source = parse_source(blobs[entry.oid], limits)
            except ParseFailure as exc:
                gaps.add(Gap("parse_error", path, 0, str(exc)))
            else:
                parsed = True
                for imp in source.imports:
                    resolver.resolve(path, name, is_pkg, imp)
                for use in source.dynamic:
                    gaps.add(Gap("dynamic_import", path, use.line, use.mechanism))
        nodes.append(ModuleNode(path, name, is_pkg, entry.oid, parsed, owners(manifest, path)))
    return Snapshot(
        tuple(sorted(nodes)),
        tuple(sorted(resolver.edges)),
        tuple(sorted(resolver.external)),
        tuple(sorted(gaps | resolver.gaps)),
    )

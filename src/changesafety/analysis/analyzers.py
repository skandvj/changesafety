"""The analyzer contract, an explicit registry, and snapshot assembly."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Protocol

from changesafety.analysis.classify import Classification, classify, is_declared
from changesafety.analysis.ignore import ineligibility
from changesafety.analysis.manifest import AnalyzerConfig, Manifest
from changesafety.analysis.ownership import input_patterns, irregular_kind, owners
from changesafety.analysis.paths import matches
from changesafety.errors import ConfigError, ToolError
from changesafety.git.adapter import TreeEntry
from changesafety.graph.model import ArtifactNode, Edge, ExternalImport, Gap, Resolution, Snapshot
from changesafety.limits import Limits

MANIFEST_ANALYZER = "manifest@1"


@dataclass(frozen=True)
class AnalysisContext:
    manifest: Manifest
    config: AnalyzerConfig
    tree: Mapping[str, TreeEntry]
    limits: Limits


class ArtifactAnalyzer(Protocol):
    """Turns the artifacts of one family into normalized dependency evidence.

    Parsing and resolution share one interface because resolution rules are
    specific to each language and the two steps are always paired.
    """

    name: str
    version: str
    languages: frozenset[str]

    def select(self, ctx: AnalysisContext) -> list[TreeEntry]:
        """Regular blobs this analyzer wants to read. Must not read content."""
        ...

    def analyze(self, ctx: AnalysisContext, blobs: Mapping[str, bytes]) -> Snapshot:
        """Return nodes, edges (source depends on target), externals, and gaps."""
        ...


class AnalyzerRegistry:
    """Explicit, in-process registration. Nothing is discovered or loaded dynamically."""

    def __init__(self, analyzers: Iterable[ArtifactAnalyzer]) -> None:
        self._by_name: dict[str, ArtifactAnalyzer] = {}
        claimed: dict[str, str] = {}
        for a in analyzers:
            if a.name in self._by_name:
                raise ValueError(f"analyzer {a.name!r} registered twice")
            for lang in a.languages:
                if lang in claimed:
                    raise ValueError(f"{lang!r} claimed by {claimed[lang]} and {a.name}")
                claimed[lang] = a.name
            self._by_name[a.name] = a

    def get(self, name: str) -> ArtifactAnalyzer:
        if name not in self._by_name:
            raise ConfigError(
                f"no analyzer registered for {name!r}; available: {sorted(self._by_name)}"
            )
        return self._by_name[name]

    def describe(self) -> dict[str, str]:
        return {n: a.version for n, a in sorted(self._by_name.items())}


@dataclass(frozen=True)
class Artifact:
    path: str
    blob: str
    type: str
    language: str | None
    classified_by: str
    components: tuple[str, ...]
    # analyzed | declared | input | documentation | manifest | unsupported | out_of_scope
    support: str
    analyzer: str | None


def contexts(
    registry: AnalyzerRegistry, manifest: Manifest, tree: Mapping[str, TreeEntry], limits: Limits
) -> list[tuple[ArtifactAnalyzer, AnalysisContext]]:
    return [
        (registry.get(name), AnalysisContext(manifest, cfg, tree, limits))
        for name, cfg in sorted(manifest.analyzers.items())
    ]


def wanted_blobs(pairs: list[tuple[ArtifactAnalyzer, AnalysisContext]]) -> list[TreeEntry]:
    return [
        e
        for a, ctx in pairs
        for e in a.select(ctx)
        if e.is_regular and e.size <= ctx.limits.max_source_bytes
    ]


def _validated(ident: str, out: Snapshot, tree: Mapping[str, TreeEntry]) -> Snapshot:
    paths = {m.path for m in out.modules}
    if len(paths) != len(out.modules) or not paths <= tree.keys():
        raise ToolError(f"analyzer {ident} returned duplicate or unknown nodes")
    for e in out.edges:
        if e.source not in paths or e.target not in paths:
            raise ToolError(f"analyzer {ident} returned an edge to an unknown node")
        if e.resolution not in set(Resolution):
            raise ToolError(f"analyzer {ident} returned unknown resolution {e.resolution!r}")
    return Snapshot(
        out.modules,
        tuple(replace(e, analyzer=ident) for e in out.edges),
        tuple(replace(x, analyzer=ident) for x in out.external),
        out.gaps,
    )


def assemble(
    manifest: Manifest,
    tree: Mapping[str, TreeEntry],
    blobs: Mapping[str, bytes],
    pairs: list[tuple[ArtifactAnalyzer, AnalysisContext]],
    manifest_path: str,
) -> tuple[Snapshot, tuple[Artifact, ...]]:
    nodes: dict[str, ArtifactNode] = {}
    producer: dict[str, str] = {}
    edges: list[Edge] = []
    external: list[ExternalImport] = []
    gaps: set[Gap] = set()
    for a, ctx in pairs:
        ident = f"{a.name}@{a.version}"
        out = _validated(ident, a.analyze(ctx, blobs), tree)
        for m in out.modules:
            if m.path in nodes:
                raise ToolError(f"{m.path!r} claimed by two analyzers")
            nodes[m.path], producer[m.path] = m, ident
        edges += out.edges
        external += out.external
        gaps |= set(out.gaps)

    strict = manifest.version >= 2
    inputs = input_patterns(manifest)
    kinds: dict[str, Classification] = {
        p: classify(e, manifest, blobs.get(e.oid, b"")[:256] if e.is_regular else b"")
        for p, e in sorted(tree.items())
    }

    def add_node(path: str) -> None:
        if path not in nodes:
            nodes[path] = ArtifactNode(
                path, "", False, tree[path].oid, False, owners(manifest, path)
            )

    if strict:
        for path, e in tree.items():
            if e.is_regular and is_declared(e, manifest):
                add_node(path)
        for d in manifest.artifact_dependencies:
            missing = [
                p for p in (d.dependent, d.target) if p not in tree or not tree[p].is_regular
            ]
            if missing:
                gaps.add(Gap("dangling_dependency", d.dependent, 0,
                             f"{d.relation} {d.target}: {missing[0]} is absent"))  # fmt: skip
                continue
            add_node(d.dependent)
            add_node(d.target)
            edges.append(
                Edge(
                    d.dependent,
                    d.target,
                    "declared",
                    0,
                    f"{d.dependent} {d.relation} {d.target}",
                    (),
                    False,
                    d.relation,
                    Resolution.DECLARED.value,
                    MANIFEST_ANALYZER,
                )
            )

    artifacts = []
    for path, k in kinds.items():
        e = tree[path]
        if path in producer:
            support = "analyzed"
        elif path == manifest_path:
            support = "manifest"
        elif not strict:
            support = "out_of_scope"
        elif not e.is_regular:
            support = "unsupported"
            if not any(g.path == path for g in gaps):
                kind = irregular_kind(e)
                gaps.add(Gap(kind, path, 0, f"tracked {kind} is not followed"))
        elif is_declared(e, manifest):
            support = "declared"
        elif any(matches(p, path) for p in inputs):
            support = "input"
        elif k.type == "documentation" and ineligibility(path, [e], False) is None:
            support = "documentation"
        else:
            support = "unsupported"
            what = f"{k.language} {k.type}" if k.language else k.type
            gaps.add(Gap("unsupported_artifact", path, 0,
                         f"no analyzer or declared coverage for {what}"))  # fmt: skip
        comps = nodes[path].components if path in nodes else owners(manifest, path)
        artifacts.append(Artifact(path, e.oid, k.type, k.language, k.method, comps, support,
                                  producer.get(path)))  # fmt: skip

    snap = Snapshot(tuple(sorted(nodes.values())), tuple(sorted(edges)),
                    tuple(sorted(external)), tuple(sorted(gaps)))  # fmt: skip
    return snap, tuple(artifacts)

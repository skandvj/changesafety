"""End-to-end analysis: commits in, deterministic facts out."""

import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from changesafety import ANALYZER_VERSION, SCHEMA_VERSION
from changesafety import telemetry as tel
from changesafety.analysis.analyzers import (
    AnalyzerRegistry,
    Artifact,
    assemble,
    contexts,
    wanted_blobs,
)
from changesafety.analysis.classify import CLASSIFIER_VERSION, needs_sniff
from changesafety.analysis.ignore import ineligibility
from changesafety.analysis.manifest import DEFAULT_MANIFEST_PATH, Manifest, parse_manifest
from changesafety.analysis.manifest_diff import GLOBAL_SECTIONS, diff_manifests
from changesafety.analysis.ownership import irregular_kind, owners
from changesafety.analysis.paths import matches, matching, validate_rel_path
from changesafety.analysis.python_adapter import default_registry
from changesafety.errors import ConfigError, InputError
from changesafety.evidence.canonical import digest, to_jsonable
from changesafety.git.adapter import GitRepo, RawChange, TreeEntry, validate_ref
from changesafety.graph.impact import ImpactGraph, Reached
from changesafety.graph.model import Edge, Gap, ModuleNode, Snapshot
from changesafety.limits import DEFAULT_LIMITS, Limits

COMPARE_MODES = ("direct", "merge-base")

LIMITATIONS = (
    "Analysis facts only: no execution plan, policy decision, fallback, or verdict.",
    "Only static import statements and declared component dependencies are followed.",
    "Python files outside python_roots, including tests, are not parsed; "
    "cross-component imports made by tests are not inferred.",
    "Dynamic import detection covers a fixed list of mechanisms and can miss others.",
    "A 'from pkg import name' without a submodule is treated as an attribute of pkg.",
    "Any coverage gap is treated as repository-wide uncertainty.",
    "Manifest ignore requests are reported and never honored.",
    "Renames are reported as a deletion plus an addition.",
)


LIMITATIONS_V2 = (
    "Analysis facts only: no execution plan, policy decision, fallback, or verdict.",
    "Only relationships found by registered analyzers or declared in the manifest are followed.",
    "Files outside configured analyzer roots, including tests, are not parsed; "
    "cross-component imports made by tests are not inferred.",
    "Declared coverage is an assertion by the manifest author and is not verified.",
    "Runtime and network dependencies are never inferred from imports.",
    "Dynamic import detection covers a fixed list of mechanisms and can miss others.",
    "Any coverage gap is treated as repository-wide uncertainty.",
    "Manifest ignore requests are reported and never honored.",
    "Renames are reported as a deletion plus an addition.",
)


@dataclass(frozen=True)
class Side:
    name: str
    commit: str
    tree: dict[str, TreeEntry]
    manifest_blob: str
    manifest: Manifest
    snapshot: Snapshot
    modules: dict[str, ModuleNode]
    artifacts: dict[str, Artifact]


@dataclass(frozen=True)
class Analysis:
    """The public report plus the in-memory inputs the planner needs."""

    report: dict[str, Any]
    base: Side
    head: Side


def _load_side(
    repo: GitRepo, name: str, commit: str, manifest_path: str, registry: AnalyzerRegistry
) -> Side:
    limits = repo.limits
    tree = repo.list_tree(commit)
    entry = tree.get(manifest_path)
    if entry is None:
        raise ConfigError(f"manifest {manifest_path!r} not found in {name} commit {commit}")
    if not entry.is_regular:
        raise ConfigError(f"manifest {manifest_path!r} in {name} is not a regular file")
    if entry.size > limits.max_manifest_bytes:
        raise ConfigError(f"manifest in {name} exceeds the size limit")
    try:
        manifest = parse_manifest(repo.read_blobs([entry])[entry.oid], limits)
    except ConfigError as exc:
        raise ConfigError(f"{name} manifest: {exc}") from None

    pairs = contexts(registry, manifest, tree, limits)
    sources = wanted_blobs(pairs)
    if sum({e.oid: e.size for e in sources}.values()) > limits.max_total_source_bytes:
        raise InputError(f"{name} sources exceed the total size limit")
    # Content sniffing reads only small files, within a fixed total budget.
    budget = limits.max_sniff_total_bytes
    have = {e.oid for e in sources}
    for e in sorted(tree.values(), key=lambda e: e.path):
        if (
            e.oid not in have
            and e.size <= min(limits.max_sniff_file_bytes, budget)
            and needs_sniff(e)
        ):
            sources.append(e)
            have.add(e.oid)
            budget -= e.size
    blobs = repo.read_blobs(sources)
    with tel.span("graph.build", side=name, files=len(tree)), \
            tel.timed("graph_build.duration", side=name):  # fmt: skip
        snapshot, artifacts = assemble(manifest, tree, blobs, pairs, manifest_path)
    return Side(
        name, commit, tree, entry.oid, manifest, snapshot,
        {m.path: m for m in snapshot.modules}, {a.path: a for a in artifacts},
    )  # fmt: skip


def _merge_sided(items: dict[str, Any]) -> list[dict[str, Any]]:
    """Combine identical facts from both sides into one record listing its sides."""
    merged: dict[Any, list[str]] = defaultdict(list)
    for side, facts in items.items():
        for fact in facts:
            merged[fact].append(side)
    return [{**to_jsonable(f), "sides": merged[f]} for f in sorted(merged)]


def _reached(r: Reached, evidence: dict[tuple[str, str], dict[str, list[Edge]]]) -> dict[str, Any]:
    steps = []
    for s in r.steps:
        step = to_jsonable(s)
        if s.kind == "import":
            key = (s.node.removeprefix("module:"), s.cause.removeprefix("module:"))
            step["evidence"] = _merge_sided(evidence[key])
        steps.append(step)
    return {"distance": r.distance, "seed": r.seed, "seed_reason": r.reason, "path": steps}


def analyze(
    repo_path: Path,
    base: str,
    head: str,
    *,
    compare: str = "direct",
    manifest_path: str = DEFAULT_MANIFEST_PATH,
    limits: Limits = DEFAULT_LIMITS,
    include_graph: bool = False,
    registry: AnalyzerRegistry | None = None,
    worktree: bool = False,
    worktree_parent: str | None = None,
) -> dict[str, Any]:
    return run_analysis(
        repo_path, base, head, compare=compare, manifest_path=manifest_path,
        limits=limits, include_graph=include_graph, registry=registry, worktree=worktree,
        worktree_parent=worktree_parent,
    ).report  # fmt: skip


def run_analysis(
    repo_path: Path,
    base: str,
    head: str,
    *,
    compare: str = "direct",
    manifest_path: str = DEFAULT_MANIFEST_PATH,
    limits: Limits = DEFAULT_LIMITS,
    include_graph: bool = False,
    registry: AnalyzerRegistry | None = None,
    worktree: bool = False,
    worktree_parent: str | None = None,
) -> Analysis:
    registry = registry or default_registry()
    validate_ref(base, limits)
    validate_ref(head, limits)
    if compare not in COMPARE_MODES:
        raise InputError(f"unknown comparison mode {compare!r}")
    validate_rel_path(manifest_path, "manifest path", limits)

    repo = GitRepo(repo_path, limits)
    requested_base, head_oid = repo.resolve_commit(base), repo.resolve_commit(head)
    if worktree:
        current = repo.resolve_commit("HEAD")
        if head_oid != current:
            raise InputError("--worktree can compare only against the current HEAD")
        worktree_parent = head_oid
        head_oid = repo.snapshot_worktree(head_oid)
    elif worktree_parent:
        worktree_parent = repo.resolve_commit(worktree_parent)
    base_oid = (
        repo.merge_base(requested_base, head_oid) if compare == "merge-base" else requested_base
    )

    b = _load_side(repo, "base", base_oid, manifest_path, registry)
    h = _load_side(repo, "head", head_oid, manifest_path, registry)
    sides = (b, h)
    analyzer = {
        "version": ANALYZER_VERSION,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "limits": to_jsonable(limits),
        "adapters": registry.describe(),
        "classifier": CLASSIFIER_VERSION,
    }

    graph = ImpactGraph()
    evidence_raw: dict[tuple[str, str], dict[str, list[Edge]]] = defaultdict(
        lambda: {"base": [], "head": []}
    )
    for side in sides:
        for e in side.snapshot.edges:
            graph.add_import(e.source, e.target, side.name)
            evidence_raw[(e.source, e.target)][side.name].append(e)
        for m in side.snapshot.modules:
            for c in m.components:
                graph.add_member(m.path, c, side.name)
        for d in side.manifest.component_dependencies:
            graph.add_declared(d.dependent, d.target, side.name)

    # A declared artifact without an owner is covered through its dependents.
    relayed = {
        s.name: {
            e.target for e in s.snapshot.edges
            if e.resolution == "declared" and s.artifacts[e.target].support == "declared"
        }
        for s in sides
    }  # fmt: skip

    module_seeds: dict[str, str] = {}
    component_seeds: dict[str, str] = {}
    check_reasons: dict[str, set[tuple[str, str]]] = defaultdict(set)
    gaps: dict[str, set[Gap]] = {s.name: set(s.snapshot.gaps) for s in sides}

    # -- changed files ----------------------------------------------------
    changes: list[RawChange] = repo.diff(base_oid, head_oid)
    changed_files = []
    for ch in changes:
        path = ch.path
        present = [s for s in sides if path in s.tree]
        comps: set[str] = set()
        inputs: set[str] = set()
        shared: set[str] = set()
        ignore_patterns: set[str] = set()
        in_suite = False
        is_module = any(path in s.modules for s in sides)
        is_manifest = path == manifest_path

        # Both manifests are consulted, so removing a mapping cannot hide a change.
        for s in sides:
            man = s.manifest
            owned = owners(man, path)
            comps.update(owned)
            file_inputs = {
                cid for cid, c in man.checks.items() if any(matches(p, path) for p in c.inputs)
            }
            file_shared: set[str] = set()
            tagged_shared = False
            for sh in man.shared_inputs:
                if any(matches(p, path) for p in sh.paths):
                    if sh.checks is None and not man.checks:
                        continue  # nothing to select, so the path stays unowned
                    tagged_shared = True
                    file_shared.update(man.checks if sh.checks is None else sh.checks)
            inputs |= file_inputs
            shared |= file_shared
            ignore_patterns.update(matching(man.ignored_paths, path))
            if man.full_suite and any(matches(p, path) for p in man.full_suite.inputs):
                in_suite = True

            entry = s.tree.get(path)
            if entry is None or is_manifest:
                continue
            if not entry.is_regular and not any(g.path == path for g in s.snapshot.gaps):
                kind = irregular_kind(entry)
                gaps[s.name].add(Gap(kind, path, 0, f"changed {kind} is not followed"))
            if not (owned or file_inputs or tagged_shared or path in relayed[s.name]):
                gaps[s.name].add(
                    Gap("unowned_path", path, 0, "no component, check input, or shared input")
                )

        if is_module:
            module_seeds[path] = f"{ch.status} file {path}"
        for c in sorted(comps):
            # A non-module file, or a module that this component owns only on the
            # other side, cannot be localized to one member: seed the component.
            if not any(c in s.modules[path].components for s in sides if path in s.modules):
                component_seeds.setdefault(c, f"{ch.status} file {path}")
        for cid in inputs:
            check_reasons[cid].add(("input_changed", path))
        for cid in shared:
            check_reasons[cid].add(("shared_input_changed", path))

        ignore = None
        if ignore_patterns:
            claimed = bool(comps or inputs or shared or in_suite or is_module or is_manifest)
            why = ineligibility(path, (s.tree[path] for s in present), claimed)
            ignore = {
                "patterns": sorted(ignore_patterns),
                "honored": False,
                "candidate": why is None,
                "ineligible_reason": why,
            }
        changed_files.append(
            {
                "path": path,
                "status": ch.status,
                "base_oid": b.tree[path].oid if path in b.tree else None,
                "head_oid": h.tree[path].oid if path in h.tree else None,
                "is_manifest": is_manifest,
                "is_module": is_module,
                "components": sorted(comps),
                "check_inputs": sorted(inputs),
                "shared_input_checks": sorted(shared),
                "in_full_suite_inputs": in_suite,
                "ignore_request": ignore,
                "artifact": to_jsonable(present[-1].artifacts[path]),
            }
        )

    # -- manifest differences --------------------------------------------
    manifest_changes = diff_manifests(b.manifest, h.manifest)
    for mc in manifest_changes:
        reason = f"manifest {mc.section} {mc.change}: {mc.id}"
        if mc.section == "components":
            component_seeds.setdefault(mc.id, reason)
        elif mc.section == "component_dependencies":
            component_seeds.setdefault(mc.id.split(" -> ")[0], reason)
        elif mc.section == "artifact_dependencies":
            dep = next(f.base if f.base is not None else f.head
                       for f in mc.fields if f.field == "dependent")  # fmt: skip
            if any(dep in s.modules for s in sides):
                module_seeds.setdefault(dep, reason)
        elif mc.section == "checks":
            check_reasons[mc.id].add(("definition_changed", mc.change))
        elif mc.section in (*GLOBAL_SECTIONS, "version"):
            gaps["head"].add(
                Gap("global_manifest_change", manifest_path, 0, f"{mc.section} changed")
            )

    # -- impact -----------------------------------------------------------
    impact = graph.propagate(module_seeds, component_seeds)
    evidence = evidence_raw

    affected_modules = []
    for path, r in impact.modules.items():
        nodes = {s.name: s.modules[path] for s in sides if path in s.modules}
        latest = list(nodes.values())[-1]
        affected_modules.append(
            {
                "module": path,
                "name": latest.name,
                "present_in": list(nodes),
                "components": sorted({c for n in nodes.values() for c in n.components}),
                **_reached(r, evidence),
            }
        )

    affected_components = []
    for cid, r in impact.components.items():
        mapped: set[str] = set()
        present_in = []
        for s in sides:
            comp = s.manifest.components.get(cid)
            if comp is None:
                continue
            present_in.append(s.name)
            mapped.update(comp.checks)
            if not comp.checks:
                gaps[s.name].add(Gap("component_without_checks", "", 0, f"component {cid!r}"))
        for check in mapped:
            check_reasons[check].add(("component_affected", cid))
        affected_components.append(
            {"component": cid, "present_in": present_in, "checks": sorted(mapped),
             **_reached(r, evidence)}
        )  # fmt: skip

    # Prerequisites travel with the checks that depend on them.
    work = sorted(check_reasons)
    while work:
        cid = work.pop()
        for s in sides:
            if cid in s.manifest.checks:
                for dep in s.manifest.checks[cid].depends_on:
                    if dep not in check_reasons:
                        work.append(dep)
                    check_reasons[dep].add(("prerequisite_of", cid))

    proposed = []
    for cid in sorted(check_reasons):
        defs = {s.name: s.manifest.checks.get(cid) for s in sides}
        proposed.append(
            {
                "check": cid,
                "present_in": [n for n, d in defs.items() if d],
                "required": {n: d.required for n, d in defs.items() if d},
                "definition_digest": {n: digest(d) for n, d in defs.items() if d},
                "reasons": [{"kind": k, "detail": v} for k, v in sorted(check_reasons[cid])],
            }
        )

    gap_list = _merge_sided(gaps)
    pairs = {s.name: {(e.source, e.target) for e in s.snapshot.edges} for s in sides}

    def edge_list(items: set[tuple[str, str]]) -> list[dict[str, str]]:
        return [{"source": a, "target": t} for a, t in sorted(items)]

    def describe(s: Side) -> dict[str, Any]:
        snap = s.snapshot
        return {
            "commit": s.commit,
            "manifest_blob": s.manifest_blob,
            "manifest_digest": s.manifest.digest,
            "graph_digest": snap.digest(analyzer),
            "modules": len(snap.modules),
            "modules_parsed": sum(m.parsed for m in snap.modules),
            "edges": len(snap.edges),
            "external_imports": len(snap.external),
            "gaps": len(snap.gaps),
            "manifest_version": s.manifest.version,
            "artifacts": dict(sorted(Counter(a.support for a in s.artifacts.values()).items())),
        }

    body: dict[str, Any] = {
        "schema": SCHEMA_VERSION,
        "kind": "analysis",
        "verdict": "NO_VERDICT",
        "analyzer": analyzer,
        "repository": {
            "root_commits": list(repo.root_commits(head_oid)),
            "shallow": repo.is_shallow(),
        },
        "comparison": {
            "mode": compare,
            "requested_base": requested_base,
            "manifest_path": manifest_path,
            "source": "worktree" if worktree_parent else "commit",
            "worktree_parent": worktree_parent,
            "base": describe(b),
            "head": describe(h),
        },
        "changed_files": changed_files,
        "manifest_changes": to_jsonable(manifest_changes),
        "edge_changes": {
            "added": edge_list(pairs["head"] - pairs["base"]),
            "removed": edge_list(pairs["base"] - pairs["head"]),
        },
        "affected_modules": affected_modules,
        "affected_components": affected_components,
        "proposed_checks": proposed,
        "coverage": {
            "status": "UNKNOWN" if gap_list else "NO_GAPS_DETECTED",
            "uncertainty_scope": "repository",
            "gaps": gap_list,
        },
        "limitations": list(
            LIMITATIONS_V2 if 2 in (b.manifest.version, h.manifest.version) else LIMITATIONS
        ),
    }
    report = {**body, "report_digest": digest(body)}
    if include_graph:  # outside the digest; each graph is covered by its graph_digest
        report["graphs"] = {
            s.name: {
                **to_jsonable(s.snapshot),
                "artifacts": to_jsonable(list(s.artifacts.values())),
            }
            for s in sides
        }
    return Analysis(report, b, h)

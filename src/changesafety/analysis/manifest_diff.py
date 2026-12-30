"""Structural differences between two manifests. Facts only; nothing is enforced."""

from dataclasses import dataclass
from typing import Any

from changesafety.analysis.manifest import Manifest
from changesafety.evidence.canonical import to_jsonable

# Sections whose effect cannot be attributed to particular components or checks.
GLOBAL_SECTIONS = ("python_roots", "external_imports", "shared_inputs", "analyzers", "artifacts")


@dataclass(frozen=True)
class FieldChange:
    field: str
    base: Any
    head: Any


@dataclass(frozen=True)
class ManifestChange:
    section: str
    id: str
    change: str  # added | removed | modified
    fields: tuple[FieldChange, ...]


def _entries(m: Manifest) -> dict[tuple[str, str], dict[str, Any]]:
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for section in (*GLOBAL_SECTIONS, "ignored_paths", "version"):
        value = getattr(m, section)
        if section == "analyzers":  # python is already covered by the two fields above
            value = {k: v for k, v in m.analyzers.items() if k != "python"}
        out[(section, "")] = {"value": to_jsonable(value)}
    for ad in m.artifact_dependencies:
        out[("artifact_dependencies", f"{ad.dependent} -> {ad.target} ({ad.relation})")] = (
            to_jsonable(ad)
        )
    for dep in m.component_dependencies:
        out[("component_dependencies", f"{dep.dependent} -> {dep.target}")] = to_jsonable(dep)
    for cid, comp in m.components.items():
        out[("components", cid)] = to_jsonable(comp)
    for cid, check in m.checks.items():
        out[("checks", cid)] = to_jsonable(check)
    if m.full_suite is not None:
        out[("full_suite", "")] = to_jsonable(m.full_suite)
    for key, value in m.policy.items():
        out[("policy", key)] = {"value": value}
    return out


def diff_manifests(base: Manifest, head: Manifest) -> list[ManifestChange]:
    old, new = _entries(base), _entries(head)
    changes = []
    for key in sorted(old.keys() | new.keys()):
        a, b = old.get(key), new.get(key)
        if a == b:
            continue
        kind = "added" if a is None else "removed" if b is None else "modified"
        a, b = a or {}, b or {}
        fields = tuple(
            FieldChange(f, a.get(f), b.get(f))
            for f in sorted(a.keys() | b.keys())
            if a.get(f) != b.get(f)
        )
        changes.append(ManifestChange(key[0], key[1], kind, fields))
    return changes

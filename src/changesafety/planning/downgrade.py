"""Detect manifest changes that may weaken required verification."""

from dataclasses import dataclass, replace

from changesafety.analysis.manifest import Check, Manifest
from changesafety.analysis.manifest_diff import GLOBAL_SECTIONS, diff_manifests
from changesafety.evidence.canonical import digest


@dataclass(frozen=True, order=True)
class Weakening:
    subject: str  # check | component | scope
    id: str
    reason: str
    binding: str  # digest an approval must cite


def _check_reasons(old: Check, new: Check) -> list[str]:
    reasons = []
    if not new.required:
        reasons.append("required check became optional")
    if set(old.depends_on) - set(new.depends_on):
        reasons.append("prerequisite removed")
    for f in ("executor", "args", "inputs", "timeout_seconds", "environment"):
        if getattr(old, f) != getattr(new, f):
            reasons.append(f"{f} changed")
    return reasons


def _shared_scope(m: Manifest, cid: str) -> set[str]:
    return {p for s in m.shared_inputs if s.checks is None or cid in s.checks for p in s.paths}


def find_weakenings(base: Manifest, head: Manifest) -> list[Weakening]:
    out: set[Weakening] = set()
    required = {cid for cid, c in base.checks.items() if c.required}
    for cid in required:
        old, new = base.checks[cid], head.checks.get(cid)
        binding = digest(old)
        if new is None:
            out.add(Weakening("check", cid, "required check removed", binding))
            continue
        if replace(old, label=None) != replace(new, label=None):
            out |= {Weakening("check", cid, r, binding) for r in _check_reasons(old, new)}
        if _shared_scope(base, cid) - _shared_scope(head, cid):
            out.add(Weakening("check", cid, "shared input scope narrowed", binding))

    guarded = {c for c, comp in base.components.items() if required & set(comp.checks)}
    # Components upstream of a guarded one also carry its obligations.
    changed = True
    while changed:
        up = {d.target for d in base.component_dependencies if d.dependent in guarded}
        changed = not up <= guarded
        guarded |= up

    for comp_id in sorted(guarded):
        old_c, new_c = base.components[comp_id], head.components.get(comp_id)
        if new_c is None:
            out.add(Weakening("component", comp_id, "component removed", comp_id))
            continue
        for cid in (set(old_c.checks) & required) - set(new_c.checks):
            out.add(Weakening("check", cid, f"unmapped from component {comp_id}",
                              digest(base.checks[cid])))  # fmt: skip

    for mc in diff_manifests(base, head):
        reason = None
        if mc.section == "components" and mc.change == "modified" and mc.id in guarded:
            if set(base.components[mc.id].paths) - set(head.components[mc.id].paths):
                reason = "component paths narrowed"
        elif mc.section in ("component_dependencies", "artifact_dependencies"):
            if mc.change == "removed":
                reason = "declared dependency removed"
        elif mc.section in (*GLOBAL_SECTIONS, "version", "policy", "full_suite"):
            reason = f"{mc.section} changed"
        if reason and required:
            out.add(Weakening("scope", f"{mc.section}:{mc.id}", reason, digest(mc)))
    return sorted(out)

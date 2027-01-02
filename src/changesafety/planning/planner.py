"""Build an immutable, deterministic verification plan. Nothing is executed here."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from changesafety import telemetry as tel
from changesafety.analysis.analyzers import AnalyzerRegistry
from changesafety.analysis.manifest import DEFAULT_MANIFEST_PATH, Check, Manifest
from changesafety.analysis.paths import matches
from changesafety.analysis.pipeline import Analysis, run_analysis
from changesafety.errors import ConfigError
from changesafety.evidence.canonical import digest, to_jsonable
from changesafety.executors.contract import ExecutorSpec
from changesafety.planning.dag import topo_order
from changesafety.planning.downgrade import find_weakenings
from changesafety.policy.approval import FULL_SUITE, Approval

PLANNER_VERSION = "3"
PLAN_SCHEMA = "changesafety.plan/v1"


@dataclass(frozen=True)
class Task:
    id: str
    role: str  # selected | full_suite
    required: bool
    executor: str
    executor_version: str
    args: tuple[str, ...]
    timeout_seconds: int
    environment: dict[str, str]
    depends_on: tuple[str, ...]
    definition: str
    allowed_skips: tuple[str, ...]
    reasons: tuple[dict[str, str], ...]
    # runnable | refused | unsupported | missing
    disposition: str
    detail: str = ""
    source_roots: tuple[str, ...] = ()


def _within(path: str, prefix: str) -> bool:
    prefix = prefix.rstrip("/")
    return prefix in ("", ".") or path == prefix or path.startswith(prefix + "/")


def _roots(spec: ExecutorSpec | None, head: Manifest) -> tuple[str, ...]:
    if spec is None:
        return ()
    return spec.source_roots({n: c.roots for n, c in head.analyzers.items()})


def _disposition(
    tid: str, approved: str | None, definition: str, executor: str, args: tuple[str, ...],
    env: Mapping[str, str], timeout: int, approval: Approval | None,
    specs: Mapping[str, ExecutorSpec],
) -> tuple[str, str]:  # fmt: skip
    spec = specs.get(executor)
    if spec is None:
        return "unsupported", f"no executor named {executor!r}"
    if why := spec.validate(args, env):
        return "unsupported", why
    if approval is None:
        return "refused", "no approval policy supplied"
    if approved != definition:
        return "refused", f"definition of {tid} is not approved"
    if timeout > approval.max_timeout_seconds:
        return "refused", "timeout exceeds the approved maximum"
    return "runnable", ""


def _weakenings(
    base: Manifest, head: Manifest, approval: Approval | None
) -> tuple[list[Any], list[Any], set[str], dict[str, str]]:
    violations: list[Any] = []
    accepted: list[Any] = []
    retired: set[str] = set()
    replacements: dict[str, str] = {}
    for w in find_weakenings(base, head):
        ok = False
        if approval is not None:
            if w.subject == "check":
                ret = approval.retires(w.id, w.binding)
                ok = ret is not None and (ret.replacement is None or ret.replacement in head.checks)
                if ok and ret is not None:
                    if w.id not in head.checks:
                        retired.add(w.id)
                    if ret.replacement:
                        replacements[w.id] = ret.replacement
            elif w.subject == "component":
                ok = w.id in approval.retired_components
            else:
                ok = w.binding in approval.scope_changes
        (accepted if ok else violations).append(to_jsonable(w))
    return violations, accepted, retired, replacements


def build_plan(
    analysis: Analysis, approval: Approval | None, specs: Mapping[str, ExecutorSpec]
) -> dict[str, Any]:
    rep = analysis.report
    base, head = analysis.base.manifest, analysis.head.manifest
    for m in (base, head):  # validate whole manifests, including unselected checks
        topo_order({cid: c.depends_on for cid, c in m.checks.items()})
    if approval and list(approval.root_commits) != rep["repository"]["root_commits"]:
        raise ConfigError("approval policy was issued for a different repository")

    violations, accepted, retired, replacements = _weakenings(base, head, approval)
    mode = approval.mode if approval else "shadow"

    # -- selection --------------------------------------------------------
    reasons: dict[str, set[tuple[str, str]]] = {}
    for pc in rep["proposed_checks"]:
        reasons[pc["check"]] = {(r["kind"], r["detail"]) for r in pc["reasons"]}
    for f in rep["changed_files"]:
        for m in (base, head):
            for cid, c in m.checks.items():
                spec = specs.get(c.executor)
                if spec and any(_within(f["path"], p) for p in spec.implicit_inputs(c.args)):
                    reasons.setdefault(cid, set()).add(("executed_path_changed", f["path"]))
    for old, new in replacements.items():
        if old in reasons:
            reasons.setdefault(new, set()).add(("replaces", old))
    for cid in retired:
        reasons.pop(cid, None)

    def defs(cid: str) -> list[Check]:
        return [m.checks[cid] for m in (base, head) if cid in m.checks]

    def prereqs(cid: str) -> set[str]:
        out = set()
        for c in defs(cid):
            for p in c.depends_on:
                if p in retired:
                    if p in replacements:
                        out.add(replacements[p])
                else:
                    out.add(p)
        return out - {cid}

    work = list(reasons)
    while work:
        cid = work.pop()
        for p in prereqs(cid):
            if p not in reasons:
                reasons[p] = set()
                work.append(p)
            reasons[p].add(("prerequisite_of", cid))

    order = topo_order({cid: prereqs(cid) for cid in reasons})
    required = {cid for cid in order if any(c.required for c in defs(cid))}
    for cid in reversed(order):  # a required task makes its prerequisites required
        if cid in required:
            required |= prereqs(cid)

    tasks: list[Task] = []
    for cid in order:
        hc = head.checks.get(cid)
        spec_c = hc or base.checks[cid]
        d = digest(spec_c)
        if hc is None:
            disp, detail = "missing", "check exists only in the base manifest"
        else:
            disp, detail = _disposition(
                cid, approval.checks.get(cid) if approval else None, d, hc.executor, hc.args,
                hc.environment, hc.timeout_seconds, approval, specs)  # fmt: skip
        spec = specs.get(spec_c.executor)
        tasks.append(Task(
            cid, "selected", cid in required, spec_c.executor, spec.version if spec else "",
            spec_c.args, spec_c.timeout_seconds, dict(spec_c.environment),
            tuple(sorted(prereqs(cid))), d,
            approval.allowed_skips.get(cid, ()) if approval else (),
            tuple({"kind": k, "detail": v} for k, v in sorted(reasons[cid])), disp, detail,
            _roots(spec, head),
        ))  # fmt: skip

    # -- full suite -------------------------------------------------------
    suite_task: Task | None = None
    suite = head.full_suite
    if suite is not None:
        d = digest(suite)
        disp, detail = _disposition(
            FULL_SUITE, approval.full_suite if approval else None, d, suite.executor, suite.args,
            {}, suite.timeout_seconds, approval, specs)  # fmt: skip
        spec = specs.get(suite.executor)
        suite_task = Task(
            FULL_SUITE, "full_suite", True, suite.executor, spec.version if spec else "",
            suite.args, suite.timeout_seconds, {}, (), d,
            approval.allowed_skips.get(FULL_SUITE, ()) if approval else (), (), disp, detail,
            _roots(spec, head),
        )  # fmt: skip
    suite_ok = suite_task is not None and suite_task.disposition == "runnable"

    # -- gaps -------------------------------------------------------------
    files = {f["path"]: f for f in rep["changed_files"]}
    ignored_docs = sorted(
        p for p, f in files.items()
        if approval and f["ignore_request"] and f["ignore_request"]["candidate"]
        and any(matches(pat, p) for pat in approval.ignored_docs)
    )  # fmt: skip
    accepted_scope = {w["id"] for w in accepted if w["subject"] == "scope"}
    residual, discharged, conditional = [], [], []
    for g in rep["coverage"]["gaps"]:
        kind = g["kind"]
        if kind == "unowned_path" and g["path"] in ignored_docs:
            discharged.append({**g, "by": "approved_docs_ignore"})
        elif kind == "global_manifest_change" and f"{g['detail'].split()[0]}:" in accepted_scope:
            discharged.append({**g, "by": "approved_scope_change"})
        elif kind == "component_without_checks" and suite_ok and approval and suite:
            comp = g["detail"].removeprefix("component '").removesuffix("'")
            cover = approval.fallback_coverage.get(comp, ())
            if (
                cover
                and set(cover) <= set(suite.covers_checks)
                and all(head.checks[c].executor == suite.executor for c in cover)
            ):
                conditional.append(
                    {
                        **g,
                        "component": comp,
                        "covered_by": [
                            {
                                "check": c,
                                "paths": list(
                                    specs[suite.executor].implicit_inputs(head.checks[c].args)
                                ),
                            }
                            for c in cover
                        ],
                    }
                )
            else:
                residual.append(g)
        else:
            residual.append(g)

    # -- empty plans ------------------------------------------------------
    empty = not tasks
    no_checks = None
    if empty and approval and not residual and not conditional and not rep["manifest_changes"]:
        if not files and approval.allow_no_diff:
            no_checks = "no_diff"
        elif files and len(ignored_docs) == len(files) and approval.allow_docs_only:
            no_checks = "docs_only"

    blockers: list[str] = []
    want_suite = mode == "shadow" or bool(residual or conditional)
    if want_suite:
        if suite_task is not None and (mode == "shadow" or suite_ok):
            why = "shadow_mode" if mode == "shadow" else "fallback"
            tasks.append(Task(**{**suite_task.__dict__, "reasons": ({"kind": why, "detail": ""},)}))
        elif mode == "shadow":
            blockers.append("shadow mode requires a declared full suite")

    cmp = rep["comparison"]
    body = {
        "schema": PLAN_SCHEMA,
        "kind": "plan",
        "verdict": "NO_VERDICT",
        "planner_version": PLANNER_VERSION,
        "inputs": {
            "base": cmp["requested_base"], "head": cmp["head"]["commit"],
            "compare": cmp["mode"], "manifest_path": cmp["manifest_path"],
            "source": cmp.get("source", "commit"),
            "worktree_parent": cmp.get("worktree_parent"),
        },
        "effective_base": cmp["base"]["commit"],
        "repository": rep["repository"],
        "analysis_digest": rep["report_digest"],
        "approval": {"policy_version": approval.policy_version, "digest": approval.digest,
                     "trust": approval.trust} if approval else None,
        "mode": mode,
        "tasks": to_jsonable(tasks),
        "violations": violations,
        "accepted_weakenings": accepted,
        "residual_gaps": residual,
        "discharged_gaps": discharged,
        "fallback_gaps": conditional,
        "ignored_docs": ignored_docs,
        "empty_selection": empty,
        "no_checks_required": no_checks,
        "blockers": blockers,
        "total_checks": len(head.checks),
        "affected_components": rep["affected_components"],
        "affected_artifacts": rep["affected_modules"],
    }  # fmt: skip
    return {**body, "plan_id": digest(body)}


def make_plan(
    repo: Path, base: str, head: str, approval: Approval | None,
    specs: Mapping[str, ExecutorSpec], *, compare: str = "direct",
    manifest_path: str = DEFAULT_MANIFEST_PATH, registry: AnalyzerRegistry | None = None,
    worktree: bool = False,
    worktree_parent: str | None = None,
) -> tuple[dict[str, Any], Analysis]:  # fmt: skip
    with tel.timed("plan.duration"):
        with tel.span("analyze") as sp:
            analysis = run_analysis(repo, base, head, compare=compare,
                                    manifest_path=manifest_path, registry=registry,
                                    worktree=worktree, worktree_parent=worktree_parent)  # fmt: skip
            sp.set(gaps=len(analysis.report["coverage"]["gaps"]))
        with tel.span("plan.build") as sp:
            plan = build_plan(analysis, approval, specs)
            sp.set(plan_id=plan["plan_id"], tasks=len(plan["tasks"]),
                   violations=len(plan["violations"]))  # fmt: skip
    return plan, analysis


def approval_template(analysis: Analysis) -> dict[str, Any]:
    """A draft approval for the head manifest. A person must review it before use."""
    head = analysis.head.manifest
    doc: dict[str, Any] = {
        "version": 1,
        "policy_version": "draft-1",
        "root_commits": analysis.report["repository"]["root_commits"],
        "trust": "attested",
        "mode": "shadow",
        "test_selection": "shadow",
        "checks": {cid: digest(c) for cid, c in head.checks.items()},
    }
    if head.full_suite:
        doc["full_suite"] = digest(head.full_suite)
    return doc

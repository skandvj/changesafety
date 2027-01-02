"""The everyday `check` command: analyze, plan, and verify one change."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from changesafety.cli.options import approval_file, want_color
from changesafety.errors import InputError
from changesafety.evidence.agent import next_action, reasons
from changesafety.evidence.canonical import pretty
from changesafety.evidence.render import render_check, render_plan, render_run, render_text
from changesafety.executors.registry import all_executors
from changesafety.executors.runner import verify
from changesafety.git.adapter import GitRepo
from changesafety.planning.planner import make_plan
from changesafety.policy.approval import ensure_outside, load_approval
from changesafety.policy.verdict import EXIT_CODES, Verdict
from changesafety.storage.local import LocalStore, default_state_dir


def _progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def run(args: argparse.Namespace) -> int:
    repo = GitRepo(args.repo)
    base, head = repo.resolve_commit(args.base), repo.resolve_commit(args.head)
    approval = load_approval(approval_file(args.approval), args.repo)
    store = LocalStore(
        ensure_outside(args.state_dir or default_state_dir(), args.repo, "state directory")
    )
    _progress("Analyzing the change")
    plan, analysis = make_plan(
        args.repo, base, head, approval, all_executors(),
        compare=args.compare, manifest_path=args.manifest, worktree=args.worktree,
    )  # fmt: skip
    trust = args.trust_head
    planned_head = plan["inputs"]["head"]
    if approval.trust == "attested" and not trust:
        trust = planned_head
        print(f"notice: trusting head {planned_head}", file=sys.stderr)
    store.put_plan(plan)
    _progress("Running the planned checks")
    run_doc = verify(
        args.repo, plan["plan_id"], approval, store, all_executors(),
        trust_head=trust, record_usage=args.record_usage, progress=_progress,
    )  # fmt: skip
    if args.format == "json":
        sys.stdout.write(pretty(_json(analysis.report, plan, run_doc)))
    elif args.verbose:
        sys.stdout.write(render_text(analysis.report))
        sys.stdout.write(render_plan(plan))
        sys.stdout.write(render_run(run_doc))
    else:
        sys.stdout.write(
            render_check(analysis.report, plan, run_doc, color=want_color(no_color=args.no_color))
        )
    verdict = run_doc.get("verdict")
    if verdict not in EXIT_CODES:
        raise InputError("check finished without a verdict")
    return EXIT_CODES[Verdict(verdict)]


def _json(report: dict[str, Any], plan: dict[str, Any], run: dict[str, Any]) -> dict[str, Any]:
    source = str(report["comparison"].get("source") or "commit")
    raw_selection = run.get("selection")
    selection = raw_selection if isinstance(raw_selection, dict) else {}
    return {
        "command": "check",
        "base": report["comparison"]["base"]["commit"],
        "head": report["comparison"]["head"]["commit"],
        "source": source,
        "plan_id": plan["plan_id"],
        "run_id": run["run_id"],
        "verdict": run.get("verdict"),
        "mode": plan["mode"],
        "changed_files": [f["path"] for f in report["changed_files"]],
        "affected_components": [c["component"] for c in report["affected_components"]],
        "tasks": [
            {"id": t["task_id"], "outcome": t["outcome"], "reason": t["reason"]}
            for t in run["tasks"]
        ],
        "reasons": reasons(run),
        "selected_tests": list(selection.get("tests") or ()),
        "shadow": run.get("shadow"),
        "selection": run.get("selection"),
        "next": next_action(run.get("verdict"), source),
        "report": report,
        "plan": plan,
        "run": run,
    }

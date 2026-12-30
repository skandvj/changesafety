"""A compact operational view of one run, built from stored evidence."""

import statistics
from collections import Counter
from datetime import datetime
from typing import Any

from changesafety.evidence.render import safe
from changesafety.telemetry import run_context

SUMMARY_SCHEMA = "changesafety.summary/v1"


def _spread(values: list[int]) -> dict[str, int] | None:
    if not values:
        return None
    return {"p50": round(statistics.median(values)), "max": max(values), "total": sum(values)}


def _elapsed(run: dict[str, Any]) -> int | None:
    if "duration_ms" in run:
        return int(run["duration_ms"])
    try:
        start = datetime.fromisoformat(run["started_at"])
        return round((datetime.now(start.tzinfo) - start).total_seconds() * 1000)
    except (KeyError, ValueError):
        return None


def run_summary(run: dict[str, Any], plan: dict[str, Any],
                timings: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """`timings` comes from the coordinator's database; local runs have none."""
    done = {t["task_id"]: t for t in run["tasks"]}
    live = {t["task_id"]: t["state"] for t in run.get("task_states", [])}
    states = {t["id"]: done[t["id"]]["outcome"] if t["id"] in done
              else live.get(t["id"], "PENDING") for t in plan["tasks"]}  # fmt: skip
    if timings:
        attempts = timings["attempts"]
    else:
        attempts = [{"task_id": t["task_id"], "attempt_no": t["attempt"], "worker_id": None,
                     "outcome": t["outcome"], "queued_ms": None, "duration_ms": t["duration_ms"]}
                    for t in run["tasks"] if t["attempt"]]  # fmt: skip
    flags = run.get("flags", [])
    gaps = Counter(g["kind"] for g in plan["residual_gaps"])
    faults = []
    for t in plan["tasks"]:
        if t["executor"] != "failspec":
            continue
        rec = done.get(t["id"], {})
        fw = rec.get("framework", {})
        faults.append({
            "task_id": t["id"], "state": states[t["id"]], "reason": rec.get("reason", ""),
            "repetitions": fw.get("repetitions"), "passed": fw.get("passed"),
            "min_passing": fw.get("min_passing"),
            "breaches": [f"{c['id']}: {c['detail']}" for c in rec.get("cases", [])
                         if c["outcome"] != "passed"],
        })  # fmt: skip
    return {
        "schema": SUMMARY_SCHEMA, "run_id": run["run_id"], "plan_id": run["plan_id"],
        "state": run.get("run_state", run["state"]), "verdict": run.get("verdict"),
        "elapsed_ms": run.get("duration_ms", timings["elapsed_ms"] if timings else _elapsed(run)),
        "progress": {"finished": len(done), "total": len(states),
                     "by_state": dict(sorted(Counter(states.values()).items()))},
        "queue_ms": _spread([a["queued_ms"] for a in attempts if a["queued_ms"] is not None]),
        "execution_ms": _spread([a["duration_ms"] for a in attempts
                         if a["outcome"] not in (None, "EXPIRED")]),
        "attempts": len(attempts),
        "retries": sum(a["attempt_no"] > 1 for a in attempts),
        "expired_leases": sum(a["outcome"] == "EXPIRED" for a in attempts),
        "rejected_completions": sum(e["event"].endswith("_rejected")
                                    for e in run.get("events", [])),
        "coverage": {"gaps": sum(gaps.values()), "by_kind": dict(sorted(gaps.items())),
                     "fallback_gaps": len(plan["fallback_gaps"]),
                     "violations": len(plan["violations"]), "blockers": len(plan["blockers"])},
        "faults": faults,
        "tasks": [{"task_id": k, "state": v,
                   "attempts": sum(a["task_id"] == k for a in attempts),
                   "duration_ms": done[k]["duration_ms"] if k in done else None}
                  for k, v in states.items()],
        "flags": flags,
        "trace_id": f"{run_context(run['run_id']).trace_id:032x}",
    }  # fmt: skip


def _counts(d: dict[str, int]) -> str:
    return ", ".join(f"{k} {v}" for k, v in d.items()) or "none"


def render_summary(s: dict[str, Any]) -> str:
    p, cov = s["progress"], s["coverage"]
    took = "unknown" if s["elapsed_ms"] is None else f"{s['elapsed_ms']} ms"
    out = [f"Run {s['run_id']}",
           f"State: {s['state']}   Verdict: {s['verdict'] or 'pending'}   Elapsed: {took}",
           f"Progress: {p['finished']}/{p['total']} tasks ({_counts(p['by_state'])})"]  # fmt: skip
    if q := s["queue_ms"]:
        out.append(f"Queue wait: p50 {q['p50']} ms, max {q['max']} ms")
    if e := s["execution_ms"]:
        out.append(f"Execution: p50 {e['p50']} ms, max {e['max']} ms, total {e['total']} ms")
    out.append(f"Attempts: {s['attempts']}   Retries: {s['retries']}   "
               f"Expired leases: {s['expired_leases']}   "
               f"Rejected results: {s['rejected_completions']}")  # fmt: skip
    out.append(f"Coverage gaps: {cov['gaps']}" + (f" ({_counts(cov['by_kind'])})"
               if cov["gaps"] else "") + f"   Policy violations: {cov['violations']}")  # fmt: skip
    out.append("")
    for t in s["tasks"]:
        ms = "" if t["duration_ms"] is None else f" {t['duration_ms']} ms"
        tries = f", {t['attempts']} attempts" if t["attempts"] > 1 else ""
        out.append(f"  {t['state']:<13} {t['task_id']}{ms}{tries}")
    if s["faults"]:
        out += ["", "Fault experiments"]
        for f in s["faults"]:
            out.append(f"  {f['state']:<13} {f['task_id']} {f['reason']}".rstrip())
            out += [f"      {b}" for b in f["breaches"]]
    if s["flags"]:
        out += ["", *(f"  [{f['level']}] {f['code']} {f['subject']}" for f in s["flags"])]
    out += ["", f"Trace id (if telemetry was on): {s['trace_id']}"]
    return "\n".join(safe(line) for line in out) + "\n"

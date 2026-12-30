"""Everything a dashboard shows for one run, assembled from stored records.

The verdict, flags, and task states are copied from the stored run. Nothing
here decides anything.
"""

from typing import Any

from changesafety.evidence.render import explain_step, step_evidence

VIEW_SCHEMA = "changesafety.view/v1"


def _steps(path: list[dict[str, Any]]) -> list[str]:
    if not path:
        return []
    return [path[0]["cause"], *(f"{s['kind']} {s['node']}" for s in path)]


def _hop(s: dict[str, Any]) -> dict[str, str]:
    ev = step_evidence(s)
    relation = ev.get("relation", "IMPORTS") if ev else ""
    return {"cause": s["cause"], "node": s["node"], "kind": s["kind"],
            "relation": relation, "text": explain_step(s)}  # fmt: skip


def run_view(run: dict[str, Any], plan: dict[str, Any], timings: dict[str, Any]) -> dict[str, Any]:
    done = {t["task_id"]: t for t in run["tasks"]}
    live = {t["task_id"]: t for t in run.get("task_states", [])}
    attempts: dict[str, list[dict[str, Any]]] = {}
    for a in timings["attempts"]:
        attempts.setdefault(a["task_id"], []).append(a)
    tasks = []
    for t in plan["tasks"]:
        rec, state = done.get(t["id"], {}), live.get(t["id"], {})
        tasks.append({
            "task_id": t["id"], "role": t["role"], "required": t["required"],
            "executor": t["executor"], "reasons": t["reasons"],
            "state": rec.get("outcome") or state.get("state", "PENDING"),
            "reason": rec.get("reason", ""), "duration_ms": rec.get("duration_ms"),
            "cases": rec.get("cases", []),
            "artifacts": [{"path": a["path"], "bytes": a["bytes"]}
                          for a in rec.get("artifacts", [])],
            "attempts": attempts.get(t["id"], []),
        })  # fmt: skip
    return {
        "schema": VIEW_SCHEMA, "run_id": run["run_id"], "plan_id": run["plan_id"],
        "state": run.get("run_state", run["state"]), "verdict": run.get("verdict"),
        "cancel_requested": run.get("cancel_requested", False),
        "mode": plan["mode"], "base": plan["effective_base"], "head": plan["inputs"]["head"],
        "elapsed_ms": timings["elapsed_ms"], "flags": run.get("flags", []),
        "explanations": [{"name": c["component"], "distance": c["distance"],
                          "reason": c["seed_reason"], "checks": c["checks"],
                          "steps": _steps(c["path"]),
                          "path": [_hop(s) for s in c["path"]]}
                         for c in plan["affected_components"]],
        "gaps": plan["residual_gaps"], "fallback_gaps": plan["fallback_gaps"],
        "violations": plan["violations"],
        "blockers": plan["blockers"], "tasks": tasks,
    }  # fmt: skip

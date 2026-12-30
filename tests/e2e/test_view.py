"""The dashboard view copies stored records and keeps their explanations."""

from changesafety.evidence.render import render_text
from changesafety.evidence.view import run_view
from tests.harness import Harness
from tests.helpers import gh

TIMINGS = {"elapsed_ms": 5, "attempts": []}


def view(plan, **run):
    doc = {"run_id": "run-1", "plan_id": plan["plan_id"], "state": "RUNNING", "tasks": [], **run}
    return run_view(doc, plan, TIMINGS)


def test_explanations_match_the_cli(greenhouse, tmp_path):
    h = Harness(greenhouse, tmp_path)
    greenhouse.append(gh("schedule"))
    plan = h.plan()
    cli = render_text(h.analysis().report)
    path = next(e for e in view(plan)["explanations"] if e["name"] == "irrigation")["path"]
    assert [(s["kind"], s["relation"]) for s in path] == [("import", "IMPORTS"), ("owns", "")]
    assert path[0]["cause"] == f"module:{gh('schedule')}"
    assert "line 1: from . import schedule" in path[0]["text"]
    assert all(f"      {s['text']}\n" in cli for s in path)


def test_declared_relation_is_kept(polyglot, tmp_path):
    h = Harness(polyglot, tmp_path)
    polyglot.append("api/booking.proto", "\n")
    hops = [s for e in view(h.plan())["explanations"] for s in e["path"]]
    declared = [s for s in hops if s["relation"] == "USES_SCHEMA"]
    assert declared
    assert "declared in manifest" in declared[0]["text"]


def test_fallback_gaps_and_cancellation_are_copied(greenhouse, tmp_path):
    greenhouse.edit_manifest(lambda d: d["components"]["lighting"].update(checks=[]))
    h = Harness(greenhouse, tmp_path)
    h.policy["fallback_coverage"] = {"lighting": ["lighting-unit"]}
    greenhouse.append(gh("lighting"))
    plan = h.plan()
    v = view(plan, cancel_requested=True)
    assert [g["component"] for g in v["fallback_gaps"]] == ["lighting"]
    assert v["cancel_requested"] is True
    assert (v["verdict"], v["flags"]) == (None, [])

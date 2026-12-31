import itertools
import json

import pytest
from hypothesis import given
from hypothesis import strategies as st

from changesafety.errors import ConfigError, ToolError
from changesafety.evidence.canonical import digest
from changesafety.executors.contract import Outcome
from changesafety.planning.dag import topo_order
from changesafety.policy.approval import parse_approval
from changesafety.policy.verdict import Evidence, evaluate
from changesafety.storage.local import LocalStore
from tests.helpers import dump


def test_topo_order():
    assert topo_order({"c": ["a"], "b": [], "a": []}) == ["a", "b", "c"]
    with pytest.raises(ConfigError, match="missing"):
        topo_order({"a": ["z"]})


@given(st.sets(st.tuples(st.integers(0, 8), st.integers(0, 8)).filter(lambda p: p[0] < p[1])))
def test_topo_respects_edges(pairs):
    deps = {str(i): [str(a) for a, b in pairs if b == i] for i in range(9)}
    order = topo_order(deps)
    assert all(order.index(str(a)) < order.index(str(b)) for a, b in pairs)


def plan(n=1, **kw):
    base = {
        "violations": [],
        "blockers": [],
        "residual_gaps": [],
        "fallback_gaps": [],
        "empty_selection": False,
        "no_checks_required": None,
        "tasks": [
            {"id": str(i), "role": "selected", "required": True, "disposition": "runnable"}
            for i in range(n)
        ],
    }
    return {**base, **kw}


LEVEL = {Outcome.SUCCESS: "PASS", Outcome.TEST_FAILED: "FAIL", Outcome.INFRA_FAILED: "ERROR",
         Outcome.TIMED_OUT: "ERROR"}  # fmt: skip


@pytest.mark.parametrize(("a", "b"), list(itertools.product(Outcome, repeat=2)))
def test_precedence(a, b):
    got = evaluate(plan(2), {"0": Evidence(a), "1": Evidence(b)}).verdict
    levels = {LEVEL.get(a, "INCONCLUSIVE"), LEVEL.get(b, "INCONCLUSIVE")}
    assert got == next(v for v in ("FAIL", "ERROR", "INCONCLUSIVE", "PASS") if v in levels)


def test_missing_evidence_and_forged_success():
    assert evaluate(plan(), {}).verdict == "INCONCLUSIVE"
    p = plan()
    p["tasks"][0]["disposition"] = "refused"
    assert evaluate(p, {"0": Evidence(Outcome.SUCCESS)}).verdict == "INCONCLUSIVE"


def test_tampered_plan(tmp_path):
    s = LocalStore(tmp_path)
    body = {"x": 1}
    pid = digest(body)
    s.put_plan({**body, "plan_id": pid})
    assert s.get_plan(pid)["x"] == 1
    next((tmp_path / "plans").iterdir()).write_text(json.dumps({"x": 2, "plan_id": pid}))
    with pytest.raises(ToolError):
        s.get_plan(pid)


GOOD = {
    "version": 1,
    "policy_version": "1",
    "root_commits": ["a" * 40],
    "trust": "attested",
    "checks": {},
}


@pytest.mark.parametrize(
    "bad",
    [
        {"version": 2},
        {"trust": "anyone"},
        {"mode": "fast"},
        {"test_selection": "fast"},
        {"checks": {"a": "yes"}},
        {"trust": "protected_ref", "protected_ref": "main"},
        {"extra": 1},
        {"root_commits": []},
    ],
)
def test_bad_approval(bad):
    assert parse_approval(dump(GOOD).encode()).mode == "shadow"
    with pytest.raises(ConfigError):
        parse_approval(dump({**GOOD, **bad}).encode())

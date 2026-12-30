"""FailSpec contracts, judgement, and lifecycle with a scripted fixture."""

import copy
import json
import shutil
import threading
from collections import Counter

import pytest
import yaml

from changesafety.errors import ConfigError, ToolError
from changesafety.executors.contract import ExecutionResult, Outcome, TaskSpec
from changesafety.executors.failspec_executor import FailSpecExecutor, contract_digest, recheck
from changesafety.executors.process import cancel_on
from changesafety.failspec import experiment
from changesafety.failspec.contract import parse_contract
from changesafety.failspec.fixture import Quarantine
from changesafety.failspec.toxiproxy import Toxiproxy
from changesafety.policy.verdict import Evidence, Verdict, evaluate
from tests.helpers import GREENHOUSE, dump

ROOT = GREENHOUSE.parent / "resilience_repo"
PATH = "contracts/cache-outage.yaml"
BASE = yaml.safe_load((ROOT / PATH).read_text())


def contract(**over):
    d = copy.deepcopy(BASE)
    d["workload"].update(interval_ms=0, requests=3, warmup=1, baseline_requests=2)
    d["recovery_ms"] = 200
    d["repetitions"] = {"count": 3, "min_passing": 3}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(d.get(k), dict):
            d[k].update(v)
        else:
            d[k] = v
    return d


class Fake:
    def __init__(self, n, mode):
        self.id, self.mode, self.faulty, self.destroyed = f"csfx-{n}", mode, False, False

    def start(self):
        if self.mode == "nostart":
            raise ToolError("docker down")

    def request(self, route, key, timeout):
        if self.mode == "sick":
            return 500, {}
        if self.faulty and self.mode == "broken":
            return 503, {}
        if self.faulty and self.mode == "hang":
            raise TimeoutError
        return 200, {"source": "store" if self.faulty else "cache", "moisture": "42"}

    def inject(self, f):
        if self.mode == "noproxy":
            raise ToolError("toxiproxy unavailable")
        self.faulty = True

    def active(self, f):
        return self.mode != "vanished"

    def clear(self):
        self.faulty = self.mode == "stuck"

    def records(self):
        return Counter()

    def destroy(self):
        self.destroyed = True
        if self.mode == "dirty" or self.mode == "broken-dirty":
            raise ToolError("container busy")


class Rig:
    def __init__(self, tmp, *modes):
        self.work, self.out = tmp / "w", tmp / "o"
        shutil.copytree(ROOT, self.work)
        self.out.mkdir()
        self.modes, self.made = list(modes), []
        self.q = Quarantine(tmp / "q")
        self.ex = FailSpecExecutor(self.make, self.q)

    def make(self, _):
        mode = self.modes.pop(0) if self.modes else "ok"
        f = Fake(len(self.made), "broken" if mode == "broken-dirty" else mode)
        if mode == "broken-dirty":
            f.destroy = lambda: Fake(0, "dirty").destroy()
        self.made.append(f)
        return f

    def run(self, doc=None, timeout=60, digest=None):
        data = dump(doc or contract()).encode()
        (self.work / PATH).write_bytes(data)
        self.spec = TaskSpec("t", "failspec", self.ex.version,
                             (PATH, digest or contract_digest(data)), timeout, {})  # fmt: skip
        return self.ex.execute(self.spec, self.work, self.out)

    def evidence(self):
        return json.loads((self.out / "failspec.json").read_text())


@pytest.mark.parametrize("name", ["cache-outage", "store-timeout"])
def test_examples_valid_and_pinned(name):
    data = (ROOT / f"contracts/{name}.yaml").read_bytes()
    parse_contract(data)
    m = yaml.safe_load((ROOT / "changesafety.yaml").read_text())
    assert m["checks"][name]["args"][1] == contract_digest(data)


@pytest.mark.parametrize("over", [
    {"fault": {"target": "prod-db.example.com"}},
    {"fault": {"target": "10.0.0.1:5432"}},
    {"fault": {"type": "shell"}},
    {"fault": {"command": "rm -rf /"}},
    {"fault": {"duration_ms": 10**9}},
    {"fault": {"type": "latency"}},
    {"fault": {"latency_ms": 5}},
    {"fixture": "anything"},
    {"workload": {"route": "http://example.com/"}},
    {"workload": {"requests": 100000}},
    {"workload": {"interval_ms": 4000}},
    {"during": {"latency": {"statistic": "p95", "budget_ms": 5000}}},
    {"during": {"invariants": ["one_record_per_key"]}},
    {"during": {"fields": {"nope": 1}}},
    {"repetitions": {"count": 2, "min_passing": 3}},
    {"version": 2},
])  # fmt: skip
def test_f2_invalid_contracts(over):
    with pytest.raises(ConfigError):
        parse_contract(dump(contract(**over)).encode())


def test_args_validation():
    ex = FailSpecExecutor()
    d = contract_digest(b"")
    assert ex.validate(("c.yaml", d), {}) is None
    for bad in [("c.yaml",), ("../c.yaml", d), ("/c.yaml", d), ("c.yaml", "x"), ("c.sh", d)]:
        assert ex.validate(bad, {})


def test_changed_contract_refused(tmp_path):
    rig = Rig(tmp_path)
    assert rig.run(digest=contract_digest(b"other")).outcome == Outcome.REFUSED
    assert rig.run(contract(fault={"target": "example.com"})).outcome == Outcome.UNSUPPORTED
    assert rig.made == []


def test_success_and_recheck(tmp_path):
    rig = Rig(tmp_path)
    r = rig.run()
    assert r.outcome == Outcome.SUCCESS
    assert all(f.destroyed for f in rig.made)
    assert len({f.id for f in rig.made}) == 3
    assert recheck(rig.spec, r, rig.out) is None
    ev = rig.evidence()
    ev["repetitions"][0]["during"][0]["status"] = 500
    (rig.out / "failspec.json").write_text(json.dumps(ev))
    assert recheck(rig.spec, r, rig.out)
    assert recheck(rig.spec, ExecutionResult(Outcome.SUCCESS, ""), rig.out)


@pytest.mark.parametrize(("mode", "outcome", "final"), [
    ("broken", Outcome.TEST_FAILED, True),
    ("hang", Outcome.TEST_FAILED, True),
    ("stuck", Outcome.TEST_FAILED, True),
    ("sick", Outcome.UNSUPPORTED, False),
    ("nostart", Outcome.INFRA_FAILED, False),
    ("noproxy", Outcome.INFRA_FAILED, True),
    ("vanished", Outcome.INFRA_FAILED, True),
])  # fmt: skip
def test_outcomes(tmp_path, mode, outcome, final):
    rig = Rig(tmp_path, mode)
    r = rig.run()
    assert (r.outcome, r.final) == (outcome, final)
    assert all(f.destroyed for f in rig.made)


def test_f2_cleanup_failure_quarantines(tmp_path):
    rig = Rig(tmp_path, "dirty")
    r = rig.run()
    assert r.outcome == Outcome.INFRA_FAILED
    assert r.cleanup_failed
    assert r.final
    assert rig.q.entries() == ["csfx-0"]
    again = rig.run()
    assert again.outcome == Outcome.INFRA_FAILED
    assert "quarantined" in again.reason
    assert len(rig.made) == 1


def test_cleanup_failure_keeps_fail(tmp_path):
    r = Rig(tmp_path, "broken-dirty").run()
    assert r.outcome == Outcome.TEST_FAILED
    plan = {
        "violations": [],
        "blockers": [],
        "residual_gaps": [],
        "fallback_gaps": [],
        "empty_selection": False,
        "tasks": [{"id": "t", "role": "selected", "required": True, "disposition": "runnable"}],
    }
    d = evaluate(plan, {"t": Evidence(r.outcome, r.cases, r.cleanup_failed)})
    assert d.verdict == Verdict.FAIL
    assert "cleanup_failed" in {f["code"] for f in d.flags}


def test_f3_latency_tolerance_and_threshold():
    def verdict(samples, tolerance, need):
        c = parse_contract(dump(contract(
            during={"latency": {"statistic": "p95", "budget_ms": 100,
                                "tolerance_percent": tolerance}},
            repetitions={"count": 3, "min_passing": need})).encode())  # fmt: skip
        obs = {"status": 200, "fields": {"source": "cache", "moisture": "42"}, "ms": 1}
        reps = [{"baseline": [obs], "complete": True, "recovered_ms": 5, "records": {},
                 "during": [{"status": 200, "ms": s,
                             "fields": {"source": "store", "moisture": "42"}}] * 3}
                for s in samples]  # fmt: skip
        return experiment.judge(c, {"repetitions": reps}, PATH)

    j = verdict([80, 110, 90], 0, 3)
    assert j.outcome == Outcome.TEST_FAILED
    assert (j.summary["latency_min_ms"], j.summary["latency_max_ms"]) == (80, 110)
    assert j.summary["latency_stdev_ms"] == 12
    assert len([c for c in j.cases if c.id.endswith("latency")]) == 3
    assert verdict([80, 110, 90], 10, 3).outcome == Outcome.SUCCESS
    assert verdict([80, 110, 90], 0, 2).outcome == Outcome.SUCCESS
    assert verdict([80, 130, 140], 10, 2).outcome == Outcome.TEST_FAILED


def test_cancel_and_timeout(tmp_path):
    rig = Rig(tmp_path)
    ev = threading.Event()
    ev.set()
    with cancel_on(ev):
        assert rig.run().outcome == Outcome.CANCELED
    assert rig.run(timeout=0).outcome == Outcome.TIMED_OUT
    assert all(f.destroyed for f in rig.made)


def test_unreachable_proxy():
    with pytest.raises(ToolError, match="unavailable"):
        Toxiproxy(1, ("cache",)).clear()
    with pytest.raises(ToolError, match="not a dependency"):
        Toxiproxy(1, ("cache",)).active(parse_contract(
            dump(contract(fault={"target": "store"})).encode()).fault)  # fmt: skip

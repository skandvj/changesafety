"""FailSpec against real Docker and Toxiproxy."""

import json
import shutil
import subprocess
import sys

import pytest
import yaml

from changesafety.executors.contract import Outcome, TaskSpec
from changesafety.executors.failspec_executor import FailSpecExecutor, contract_digest
from changesafety.failspec import fixture
from changesafety.failspec.fixture import DockerFixture, Quarantine, docker, docker_ready
from tests.harness import Harness
from tests.helpers import GREENHOUSE, Repo, dump

ROOT = GREENHOUSE.parent / "resilience_repo"
pytestmark = pytest.mark.skipif(not docker_ready(), reason="needs Docker and failspec images")


@pytest.fixture
def app(tmp_path):
    shutil.copytree(ROOT, tmp_path / "app")
    return tmp_path / "app"


def run(app, name, edit=None):
    path = f"contracts/{name}.yaml"
    doc = yaml.safe_load((ROOT / path).read_text())
    doc["repetitions"] = {"count": 1, "min_passing": 1}
    if edit:
        edit(doc)
    data = dump(doc).encode()
    (app / path).write_bytes(data)
    out = app.parent / "out"
    out.mkdir(exist_ok=True)
    ex = FailSpecExecutor(quarantine=Quarantine(app.parent / "q"))
    r = ex.execute(TaskSpec(name, "failspec", ex.version, (path, contract_digest(data)), 120, {}),
                   app, out)  # fmt: skip
    ev = json.loads((out / "failspec.json").read_text())
    for rep in ev["repetitions"]:
        assert fixture.leftovers(rep["fixture"]) == []
    return r, ev


def patch(app, name, a, b):
    f = app / "src/greenhouse" / name
    assert a in f.read_text()
    f.write_text(f.read_text().replace(a, b))


def test_f1_cache_outage(app):
    assert run(app, "cache-outage")[0].outcome == Outcome.SUCCESS
    patch(app, "moisture.py", "pass  # fall back to the store", "raise")
    r, _ = run(app, "cache-outage")
    assert r.outcome == Outcome.TEST_FAILED
    assert "503" in r.reason


def test_store_timeout_duplicates(app):
    assert run(app, "store-timeout")[0].outcome == Outcome.SUCCESS
    patch(app, "waterlog.py", '"EVAL", APPEND_ONCE, 0, key', '"RPUSH", "waterings", key')
    r, _ = run(app, "store-timeout")
    assert r.outcome == Outcome.TEST_FAILED
    assert "one_record_per_key" in r.reason


def test_f3_real_latency_breach(app):
    def edit(d):
        d["fault"].update(type="latency", target="store", latency_ms=150)
        d["during"]["fields"] = {"moisture": 42}
        d["during"]["latency"] = {"statistic": "p50", "budget_ms": 100}
        d["workload"]["requests"] = 3
        d["repetitions"] = {"count": 2, "min_passing": 2}

    patch(app, "kv.py", "timeout=0.2", "timeout=1.5")
    patch(app, "moisture.py", "if cached is not None:", "if False:")
    r, ev = run(app, "cache-outage", lambda d: (edit(d), d["baseline"].update(fields={})))
    assert r.outcome == Outcome.TEST_FAILED
    assert "latency" in r.reason
    assert r.framework["latency_min_ms"] >= 150
    assert len(ev["repetitions"]) == 2


def test_isolation_and_quarantine_release(app, tmp_path):
    fx = DockerFixture(app)
    try:
        fx.start()
        info = json.loads(docker("inspect", f"{fx.id}-app"))[0]
        assert info["Mounts"] == [] or all(m["Type"] == "tmpfs" for m in info["Mounts"])
        assert list(info["NetworkSettings"]["Networks"]) == [f"{fx.id}-in"]
        assert info["Config"]["User"] == "65534:65534"
        assert docker("network", "inspect", "-f", "{{.Internal}}", f"{fx.id}-in").strip() == "true"
        q = Quarantine(tmp_path / "q")
        q.add(fx.id, "test")
        assert q.release() == [fx.id]
        assert fixture.leftovers(fx.id) == []
    finally:
        fx.destroy()


def test_dead_app_is_inconclusive(app):
    (app / "src/greenhouse/service.py").write_text("raise SystemExit(1)\n")
    assert run(app, "cache-outage")[0].outcome == Outcome.UNSUPPORTED


def test_planned_and_verified(tmp_path):
    repo = Repo(tmp_path / "r")
    repo.files = {p.relative_to(ROOT).as_posix(): p.read_text()
                  for p in ROOT.rglob("*") if p.is_file()}  # fmt: skip
    h = Harness(repo, tmp_path)
    h.execs["failspec"] = FailSpecExecutor(quarantine=Quarantine(tmp_path / "q"))
    repo.append("src/greenhouse/waterlog.py", "\n# edit\n")
    doc = h.run()
    assert doc["verdict"] == "PASS"
    assert [t["task_id"] for t in doc["tasks"]] == ["store-timeout", "@full-suite"]


def test_cli_check():
    res = subprocess.run([sys.executable, "-m", "changesafety.cli.main", "failspec", "check",
                          ROOT / "contracts/cache-outage.yaml"], capture_output=True,
                         text=True)  # fmt: skip
    assert "sha256:" in res.stdout

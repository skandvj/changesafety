import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi.testclient import TestClient

from changesafety.coordinator.api import create_app
from changesafety.coordinator.service import Worker
from changesafety.executors.contract import Outcome
from changesafety.executors.pytest_executor import default_executors
from changesafety.storage.postgres import PgStore, Settings

TOKEN = "t" * 32


def client(env):
    return TestClient(create_app(env.coord, TOKEN), headers={"Authorization": f"Bearer {TOKEN}"})


def test_api_flow(env):
    c = client(env)
    env.plan()
    assert c.get("/v1/metrics", headers={"Authorization": "Bearer nope"}).status_code == 401
    pid = c.post("/v1/plans", json={"base": env.base, "head": env.head}).json()["plan_id"]
    assert c.get(f"/v1/plans/{pid}").status_code == 200
    body = {"plan_id": pid, "trust_head": env.head}
    assert c.post("/v1/runs", json=body).status_code == 422
    h = {"Idempotency-Key": "one"}
    run = c.post("/v1/runs", json=body, headers=h).json()["run_id"]
    assert c.post("/v1/runs", json={"plan_id": pid}, headers=h).status_code == 409
    assert c.get(f"/v1/runs/{run}/junit").status_code == 409
    env.drain()
    assert c.get(f"/v1/runs/{run}").json()["verdict"] == "PASS"
    assert "<testsuite" in c.get(f"/v1/runs/{run}/junit").text
    assert c.get("/v1/metrics").json()["runs"] == {"PASSED": 1}
    assert c.get("/v1/runs/nope").status_code == 404
    assert c.post("/v1/plans", json={"base": "--x", "head": "HEAD"}).status_code == 400
    assert c.post(f"/v1/runs/{run}/cancel").json()["run_state"] == "PASSED"


def test_database_down(env):
    env.coord.store = PgStore("host=/nonexistent user=x")
    assert client(env).get("/v1/metrics").status_code == 503


def test_real_pytest_and_cancellation(env):
    env.coord.executors = default_executors()
    env.repo.write("tests/test_lighting.py", "import time\ndef test_slow():\n    time.sleep(60)\n")
    env.store.settings = Settings(lease_seconds=1.5)
    run = env.submit()
    th = threading.Thread(target=Worker(env.coord, "w").run_once)
    th.start()
    time.sleep(3)  # longer than one lease: heartbeats must keep it alive
    assert env.store.reap() == 0
    env.store.cancel(run)
    th.join(15)
    assert not th.is_alive()
    doc = env.store.get_run(run)
    assert doc["run_state"] == "CANCELED"
    assert doc["attempts"][0]["outcome"] == "CANCELED"


def test_demo_with_separate_processes():
    script = Path(__file__).parents[2] / "examples" / "coordinator_demo.py"
    res = subprocess.run([sys.executable, script], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "same run: True" in res.stdout


def test_dashboard_reads(env):
    c = client(env)
    run = env.submit()
    assert c.get("/v1/runs").status_code == 200
    assert [r["run_id"] for r in c.get("/v1/runs?limit=5").json()] == [run]
    assert c.get("/v1/runs?limit=0").status_code == 422
    assert c.get("/v1/runs", headers={"Authorization": "x"}).status_code == 401
    v = c.get(f"/v1/runs/{run}/view").json()
    assert v["verdict"] is None
    assert v["explanations"][0]["steps"][0].startswith("module:")
    assert {t["state"] for t in v["tasks"]} == {"READY"}
    env.drain()
    v = c.get(f"/v1/runs/{run}/view").json()
    doc = c.get(f"/v1/runs/{run}").json()
    assert (v["verdict"], v["flags"]) == (doc["verdict"], doc["flags"])
    tries = [a for t in v["tasks"] for a in t["attempts"]]
    assert len(tries) == 2
    assert all(a["duration_ms"] >= 0 and a["start_ms"] >= 0 for a in tries)
    assert c.get("/v1/runs").json()[0]["verdict"] == "PASS"
    assert c.get("/v1/runs/nope/view").status_code == 404


def test_view_requires_token_and_elapsed_stops(env):
    c = client(env)
    run = env.submit()
    assert c.get(f"/v1/runs/{run}/view", headers={"Authorization": "x"}).status_code == 401
    lease = env.store.claim("w")
    env.store.complete(lease, {**env.record(lease, Outcome.SUCCESS), "duration_ms": 1234})
    env.drain()
    v = c.get(f"/v1/runs/{run}/view").json()
    took = [a["duration_ms"] for t in v["tasks"] for a in t["attempts"]]
    assert 1234 in took
    time.sleep(0.05)
    assert c.get(f"/v1/runs/{run}/view").json()["elapsed_ms"] == v["elapsed_ms"]

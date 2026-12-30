"""Telemetry and run summaries across the coordinator, workers, and queue."""

import json
import logging
import shutil
import threading

import pytest

from changesafety import telemetry as tel
from changesafety.coordinator.commands import _sample
from changesafety.errors import ToolError
from changesafety.executors.contract import Outcome
from changesafety.telemetry.setup import JsonFormatter, configured
from tests.integration.test_remote import ENROLL, Cluster, result, status
from tests.integration.test_service import TOKEN, client
from tests.observe import Broken, capture

UP = "00-" + "1" * 32 + "-" + "2" * 16 + "-01"


@pytest.fixture
def cl(env, seen):
    c = Cluster(env)
    yield c
    for f in reversed(c.cleanup):
        f()


def work(w):
    while w.run_once():
        pass


def test_trace_spans_api_coordinator_and_worker(cl, seen):
    env, api = cl.env, client(cl.env)
    env.plan()
    h = {"traceparent": UP}
    pid = api.post("/v1/plans", json={"base": env.base, "head": env.head}, headers=h).json()[
        "plan_id"
    ]
    run = api.post("/v1/runs", json={"plan_id": pid, "trust_head": env.head},
                   headers={**h, "Idempotency-Key": "k"}).json()["run_id"]  # fmt: skip
    work(cl.worker())
    assert cl.done(run)["verdict"] == "PASS"

    http = seen.named("http POST")
    assert [s.attributes["route"] for s in http] == ["/v1/plans", "/v1/runs"]
    assert {s.context.trace_id for s in http} == {tel.parse(UP).trace_id}
    assert seen.one("plan.create").parent.span_id == http[0].context.span_id
    submit, root = seen.one("run.submit"), seen.one("run")
    assert submit.links[0].context.span_id == root.context.span_id
    assert root.links[0].context.span_id == submit.context.span_id

    mine = {s.context.span_id: s for s in seen.spans if s.context.trace_id == root.context.trace_id}
    for s in mine.values():
        assert s is root or s.parent.span_id in mine, s.name

    def parent(name):
        return {mine[s.parent.span_id].name for s in seen.named(name)}

    assert parent("attempt") == parent("queue.wait") == parent("policy.evaluate") == {"run"}
    assert parent("worker.attempt") == {"attempt"}
    assert parent("execute") == {"worker.attempt"}
    assert parent("rpc.complete") == {"complete"}
    assert parent("artifacts.verify") == {"rpc.complete"}
    assert seen.named("rpc.fetch_source")
    assert seen.named("rpc.upload_artifact")

    assert seen.metric("runs", state="PASSED") == 1
    assert seen.metric("dispatch.lag") == 2
    assert seen.metric("artifact_upload.duration") == 2
    assert TOKEN not in seen.dump()
    assert ENROLL not in seen.dump()


def test_reads_traced_only_on_request(env, seen):
    api = client(env)
    api.get("/v1/metrics")
    assert not seen.spans
    api.get("/v1/runs/private-text?q=private-text", headers={"traceparent": UP})
    assert seen.one("http GET").attributes["route"] == "/v1/runs/{run_id}"
    assert "private-text" not in seen.dump()


def test_retry_links_to_expired_attempt(cl, seen):
    env = cl.env
    run = env.submit()
    old, new = cl.worker(), cl.worker()
    a = old.acquire()
    env.expire()
    env.store.reap()
    env.store.reap()  # the second pass makes the retry ready
    work(new)
    assert status(old, result(a)) == "REJECTED"
    cl.done(run)
    mine = [s for s in seen.named("attempt") if s.attributes["task_id"] == a.task.id]
    first, second = sorted(mine, key=lambda s: s.attributes["attempt"])
    assert first.attributes["outcome"] == "EXPIRED"
    assert not first.status.is_ok
    assert second.links[0].context.span_id == first.context.span_id
    assert seen.metric("lease_expirations") == 1
    assert seen.metric("retries", reason="expired") == 1
    assert seen.metric("recovery.delay") == 1
    assert seen.metric("rejected_completions", reason="stale") == 1

    s = client(env).get(f"/v1/runs/{run}/summary").json()
    assert (s["attempts"], s["retries"], s["expired_leases"], s["rejected_completions"]) == (
        3,
        1,
        1,
        1,
    )
    assert s["queue_ms"]["max"] >= 0
    assert s["trace_id"] == f"{first.context.trace_id:032x}"


def test_foreign_context_from_worker_ignored(cl, seen):
    run = cl.env.submit()
    w = cl.worker()
    a = w.acquire()
    with tel.adopt(tel.parse(UP)):
        assert status(w, result(a)) == "ACCEPTED"
    assert seen.one("rpc.complete").context.trace_id == tel.run_context(run).trace_id


def test_no_context_sent_when_off(env):
    c = Cluster(env)
    try:
        env.submit()
        assert c.worker().acquire().traceparent == ""
    finally:
        for f in reversed(c.cleanup):
            f()


def test_missing_evidence(env, seen):
    run = env.submit()
    lease = env.store.claim("w1")
    rec = env.record(lease, Outcome.SUCCESS)
    rec["artifacts"] = [{"path": f"tasks/{lease.position:04d}/1/gone", "bytes": 1,
                         "digest": "sha256:0"}]  # fmt: skip
    with tel.adopt(tel.run_context(run)):
        env.coord.complete(lease, rec)
    assert seen.one("artifacts.verify").attributes["error.type"] == "invalid_artifact"
    assert seen.metric("retries", reason="infra") == 1

    lease = env.store.claim("w1")
    env.store.complete(lease, env.record(lease, Outcome.SUCCESS))
    env.sql("DELETE FROM evidence")
    env.store.reap()
    last = env.store.claim("w1")
    with pytest.raises(ToolError):
        env.store.complete(last, env.record(last, Outcome.SUCCESS))
    assert not seen.named("run")
    assert len(seen.named("attempt")) == 2  # the rolled-back completion left no trace


def test_rollback_emits_nothing(env, seen):
    plan = env.plan()

    def fp(name):
        raise RuntimeError(name)

    env.store.failpoint = fp
    with pytest.raises(RuntimeError):
        env.store.create_run(plan, "k", "x", {})
    env.store.failpoint = lambda _: None
    env.store.create_run(plan, "k", "x", {})
    env.store.failpoint = fp
    with pytest.raises(RuntimeError):
        env.store.claim("w1")
    assert not seen.named("queue.wait")
    assert seen.metric("dispatch.lag") == 0


def test_invalid_policy(env, seen):
    run = env.submit()
    env.approval.write_text("private-text: [")
    r = client(env).post("/v1/plans", json={"base": env.base, "head": env.head})
    assert r.status_code >= 400
    assert seen.one("plan.create").attributes["error.type"]
    env.drain()
    doc = env.store.get_run(run)
    assert doc["verdict"] != "PASS"
    assert seen.one("run").attributes["state"] == doc["run_state"]
    assert "private-text" not in seen.dump()


def test_cancel_and_live_summary(env, seen):
    run = env.submit()
    api = client(env)
    s = api.get(f"/v1/runs/{run}/summary").json()
    assert s["verdict"] is None
    assert s["progress"] == {"finished": 0, "total": 2, "by_state": {"READY": 2}}
    stop = threading.Event()
    stop.set()
    _sample(env.store, stop)
    assert seen.metric("tasks", state="READY") == 2
    env.store.cancel(run)
    assert seen.metric("runs", state="CANCELED") == 1
    assert api.get("/v1/runs/nope/summary").status_code == 404
    assert api.get(f"/v1/runs/{run}/summary", headers={"Authorization": "x"}).status_code == 401


@pytest.mark.parametrize("mode", ["broken", "outage"])
def test_verdict_survives_telemetry_failure(env, mode):
    env.fake.script = {"lighting-unit": Outcome.TEST_FAILED}
    c = Cluster(env)
    c.ex.script = env.fake.script
    try:
        with configured("otlp:http://127.0.0.1:9" if mode == "outage" else "off", "t"):
            if mode == "broken":
                tel.install(Broken())
            run = env.submit()
            work(c.worker())
            assert c.done(run)["verdict"] == "FAIL"
    finally:
        tel.install(None)
        for f in reversed(c.cleanup):
            f()


def test_structured_logs_correlate(env):
    lines = []

    class H(logging.Handler):
        def emit(self, record):
            lines.append(json.loads(self.format(record)))

    h = H()
    h.setFormatter(JsonFormatter("t"))
    level = tel.log.level
    tel.log.addHandler(h)
    tel.log.setLevel(logging.INFO)
    try:
        with capture(events=True):
            run = env.submit()
            env.drain()
    finally:
        tel.log.removeHandler(h)
        tel.log.setLevel(level)
    events = [x["event"] for x in lines]
    assert events[0] == "run_created"
    assert events[-1] == "run_finished"
    assert {"task_leased", "attempt_finished"} <= set(events)
    assert {x["trace_id"] for x in lines} == {f"{tel.run_context(run).trace_id:032x}"}


@pytest.mark.skipif(not shutil.which("redis-server"), reason="needs redis-server")
def test_trace_crosses_the_queue(env, seen):
    from changesafety.dispatch.devredis import dev_redis
    from changesafety.dispatch.streams import StreamDispatch
    from tests.integration.test_streams import CFG, reg

    with dev_redis() as rds:
        d = StreamDispatch(env.store, rds.url, CFG)
        d._ensure_group()
        try:
            run = env.submit()
            d.publish()
            (_, one), (mid, two) = d.r.xrange(CFG.stream)
            assert tel.parse(one["traceparent"]).trace_id == tel.run_context(run).trace_id
            d.r.xdel(CFG.stream, mid)
            d.r.xadd(CFG.stream, {**two, "traceparent": UP})
            w = reg(env)
            for i in "ab":
                assert d.acquire(w, i, 0)[0]
            first, second = seen.named("dispatch.consume")
            assert first.parent.span_id == tel.parse(one["traceparent"]).span_id
            assert second.parent.span_id == tel.run_context(run).span_id
            assert {s.attributes["via"] for s in seen.named("queue.wait")} == {"stream"}
            assert seen.metric("dispatch_events", event="delivered") == 2
        finally:
            d.stop()

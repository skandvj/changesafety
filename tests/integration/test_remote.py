"""Remote workers over real gRPC and PostgreSQL."""

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import grpc
import pytest
from fastapi.testclient import TestClient

from changesafety.coordinator.api import create_app
from changesafety.errors import InputError
from changesafety.executors.contract import ExecutionResult, Outcome
from changesafety.executors.process import _CANCEL
from changesafety.executors.pytest_executor import default_executors, recheck
from changesafety.executors.runner import now
from changesafety.remote import worker_pb2 as pb
from changesafety.remote.protocol import MAX_ARTIFACT, sha256
from changesafety.remote.server import RemoteServer, WorkerService
from changesafety.remote.worker import Rejected, RemoteWorker, Unavailable, capabilities
from changesafety.storage.postgres import PgStore, Settings, requirements
from tests.harness import FakeExecutor, Harness
from tests.helpers import dump, polyglot_files

ENROLL = "e" * 32
ROOT = Path(__file__).parents[2]


def until(fn, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if v := fn():
            return v
        time.sleep(0.05)
    raise AssertionError("condition not reached")


class Exec(FakeExecutor):
    """Fake executor that writes an artifact and can block."""

    def __init__(self):
        super().__init__()
        self.gate = None
        self.running = self.peak = 0
        self.lock = threading.Lock()
        self.delay = 0

    def execute(self, spec, workdir, outdir):
        assert (workdir / "changesafety.yaml").exists()
        assert spec.source_roots == ("src",)
        with self.lock:
            self.running += 1
            self.peak = max(self.peak, self.running)
        try:
            time.sleep(self.delay)
            while self.gate and not self.gate.is_set():
                if _CANCEL.get().wait(0.02):
                    return ExecutionResult(Outcome.CANCELED, "stopped")
            (outdir / "output.log").write_bytes(b"hello " * 60000)  # more than one chunk
            r = super().execute(spec, workdir, outdir)
            return ExecutionResult(r.outcome, r.reason, 0, r.cases, 1, r.environment,
                                   ("output.log",), {"a": True, "b": 3, "c": "x"})  # fmt: skip
        finally:
            with self.lock:
                self.running -= 1


class Cluster:
    def __init__(self, env):
        self.env, self.store = env, env.store
        self.ex = Exec()
        self.faults = {}
        self.cleanup = []
        self.start()

    def fp(self, name):
        if f := self.faults.get(name):
            f()

    def start(self, port=0, **kw):
        self.svc = WorkerService(self.env.coord, ENROLL, poll=0.05, failpoint=self.fp, **kw)
        self.server = RemoteServer(self.svc, f"127.0.0.1:{port}", reap_every=0.1).start()
        self.addr = f"127.0.0.1:{self.server.port}"
        self.cleanup.append(self.server.stop)

    def worker(self, register=True, **kw):
        kw.setdefault("retry_budget", 10)
        w = RemoteWorker(self.addr, kw.pop("token", ENROLL), kw.pop("execs", {"pytest": self.ex}),
                         **kw)  # fmt: skip
        self.cleanup.append(w.close)
        if register:
            w.register()
        return w

    def background(self, w):
        th = threading.Thread(target=w.serve, daemon=True)
        th.start()
        self.cleanup.append(lambda: (w.abandon(), th.join(20)))
        return th

    def done(self, run):
        doc = until(lambda: (d := self.store.get_run(run))["run_state"] != "RUNNING" and d)
        check_invariants(self.env)
        return doc


def check_invariants(env):
    q = env.sql
    # Every finished task has exactly one matching piece of evidence.
    assert not q("SELECT 1 FROM tasks t JOIN runs r USING (run_id) LEFT JOIN evidence e "
                 "USING (run_id, task_id) WHERE r.state <> 'RUNNING' "
                 "AND (e.outcome IS NULL OR e.outcome <> t.state)")  # fmt: skip
    # At most one non-retryable accepted attempt per task, and it backs the evidence.
    assert not q(
        "SELECT 1 FROM attempts WHERE result_digest IS NOT NULL "
        "AND outcome <> 'INFRA_FAILED' GROUP BY run_id, task_id HAVING count(*) > 1"
    )
    assert not q("SELECT 1 FROM evidence e JOIN attempts a USING (run_id, task_id) "
                 "WHERE a.result_digest IS NOT NULL AND a.outcome <> 'INFRA_FAILED' "
                 "AND a.attempt_no IS DISTINCT FROM e.attempt_no")  # fmt: skip
    assert not q(
        "SELECT 1 FROM attempts a JOIN tasks t USING (run_id, task_id) "
        "JOIN runs r USING (run_id) WHERE r.state <> 'RUNNING' AND a.outcome IS NULL"
    )
    # No task started before its prerequisite finished.
    assert not q("SELECT 1 FROM task_dependencies d "
                 "JOIN attempts a ON a.run_id = d.run_id AND a.task_id = d.task_id "
                 "JOIN evidence p ON p.run_id = d.run_id AND p.task_id = d.prerequisite_id "
                 "WHERE a.started_at < p.created_at OR p.outcome <> 'SUCCESS'")  # fmt: skip


@pytest.fixture
def cl(env):
    c = Cluster(env)
    yield c
    for f in reversed(c.cleanup):
        f()


def result(a, **kw):
    base = {"lease": a.lease, "revision": a.revision, "outcome": "SUCCESS", "reason": "ok",
            "exit_code": 0, "collected": 1, "started_at": now(), "finished_at": now(),
            "cases": [pb.Case(id="t::x", path="t", outcome="passed")]}  # fmt: skip
    return pb.CompleteRequest(**{**base, **kw})


def ref(data, name="output.log"):
    return pb.ArtifactRef(name=name, digest=sha256(data), size=len(data))


def status(w, req):
    return pb.CompleteReply.Status.Name(w.call("CompleteAttempt", req).status)


def code(fn, *args, **kw):
    with pytest.raises(Rejected) as e:
        fn(*args, **kw)
    return e.value.code.name


def once(exc):
    fired = []

    def f():
        if not fired:
            fired.append(1)
            raise exc

    return f


def drop():
    from changesafety.remote.server import _Abort

    return once(_Abort(grpc.StatusCode.UNAVAILABLE, "injected"))


# -- normal operation -------------------------------------------------------


def test_full_run_with_artifacts(cl):
    run = cl.env.submit("soil")
    w = cl.worker()
    while w.run_once():
        pass
    doc = cl.done(run)
    assert doc["verdict"] == "PASS"
    assert {a["worker_id"] for a in doc["attempts"]} == {w.id}
    rec = doc["tasks"][0]
    assert rec["framework"] == {"a": True, "b": 3, "c": "x"}
    api = TestClient(create_app(cl.env.coord, "t" * 20),
                     headers={"Authorization": "Bearer " + "t" * 20})  # fmt: skip
    path = rec["artifacts"][0]["path"]
    assert api.get(f"/v1/runs/{run}/artifacts/{path}").content.startswith(b"hello")
    assert api.get(f"/v1/runs/{run}/artifacts/other").status_code == 404
    assert api.get("/v1/workers").json()[0]["worker_id"] == w.id
    assert "secret_hash" not in api.get("/v1/workers").text
    assert api.post(f"/v1/workers/{w.id}/drain").json()["state"] == "DRAINING"
    assert w.acquire() is None
    assert w.draining.is_set()


def test_bounded_concurrency(cl):
    run = cl.env.submit("units")
    cl.ex.delay = 0.3
    w = cl.worker(concurrency=2)
    cl.background(w)
    assert cl.done(run)["verdict"] == "PASS"
    assert cl.ex.peak == 2


def test_server_enforces_concurrency(cl):
    cl.env.submit("units")
    w = cl.worker(concurrency=2)
    with ThreadPoolExecutor(5) as pool:
        got = [a for a in pool.map(lambda _: w.acquire(), range(5)) if a]
    assert len(got) == 2


def test_capability_routing(cl):
    cl.env.submit()
    cl.env.sql("UPDATE tasks SET requires = requires || '{env:platform=plan9}'::text[] "
               "WHERE position = 0")  # fmt: skip
    plain = cl.worker(concurrency=2)
    other = cl.worker(labels=["executor:pytest@old"])
    assert other.acquire() is None
    assert plain.acquire().task.id == "@full-suite"
    assert plain.acquire() is None
    special = cl.worker(labels=[*capabilities({"pytest": cl.ex}), "env:platform=plan9"])
    assert special.acquire().task.id == "lighting-unit"


def test_requirements_match_backfill(env):
    env.repo.files = polyglot_files()
    env.repo.edit_manifest(lambda m: m["checks"]["fares-unit"].update(
        environment={"python": "3.13"}))  # fmt: skip
    h = Harness(env.repo, env.approval.parent)
    env.repo.append("src/ferry/fares.py")
    plan = h.plan()
    env.store.put_plan(plan)
    env.store.create_run(plan, "k", "x", {})
    before = env.sql("SELECT requires FROM tasks ORDER BY position")
    assert any("env:python=3.13" in r["requires"] for r in before)
    assert before[0]["requires"] == requirements(plan["tasks"][0])
    sql = (ROOT / "src/changesafety/storage/migrations/002_remote_workers.sql").read_text()
    env.sql("UPDATE tasks SET requires = '{}'")
    env.sql(sql[sql.index("UPDATE tasks") : sql.index("-- Lets")])
    after = env.sql("SELECT requires FROM tasks ORDER BY position")
    assert [sorted(r["requires"]) for r in after] == [sorted(r["requires"]) for r in before]


def test_revoked_approval_never_dispatched(cl):
    run = cl.env.submit()
    cl.env.policy["policy_version"] = "2"
    cl.env.save()
    w = cl.worker()
    assert w.acquire() is None
    assert w.acquire() is None
    assert set(cl.env.states(run).values()) == {"REFUSED"}


# -- authentication and validation -------------------------------------------


def test_authentication(cl):
    cl.env.submit()
    assert code(cl.worker(False, token="x" * 32).register) == "UNAUTHENTICATED"
    a, b = cl.worker(), cl.worker()
    task = a.acquire()
    # The enrollment token cannot be used after registration.
    assert code(cl.worker(False).acquire) == "UNAUTHENTICATED"
    # Another worker cannot touch this lease.
    assert code(b.call, "RenewLease", task.lease) == "PERMISSION_DENIED"
    assert code(status, b, result(task)) == "PERMISSION_DENIED"
    assert code(b._upload, task.lease, ref(b"x"), b"x") == "PERMISSION_DENIED"
    assert code(b._source, task) == "PERMISSION_DENIED"
    b.token = a.id + ".forged"
    assert code(b.acquire) == "UNAUTHENTICATED"


def test_deadline_required_and_enforced(cl):
    w = cl.worker(deadline=0.3, retry_budget=0)
    with pytest.raises(grpc.RpcError) as e:
        w.stub.AcquireTask(pb.AcquireRequest(request_id="r"))
    assert e.value.code() == grpc.StatusCode.INVALID_ARGUMENT
    cl.faults["acquire:before"] = lambda: time.sleep(1)
    t = time.monotonic()
    with pytest.raises(Unavailable):
        w.acquire()
    assert time.monotonic() - t < 0.9


def test_plaintext_refused_off_host(cl):
    with pytest.raises(InputError):
        RemoteServer(cl.svc, "0.0.0.0:9999")
    with pytest.raises(InputError):
        RemoteWorker("10.0.0.1:9999", ENROLL, {})


@pytest.mark.skipif(not shutil.which("openssl"), reason="needs openssl")
def test_tls(cl, tmp_path):
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-keyout", key, "-out", crt, "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost"], check=True,
                   capture_output=True)  # fmt: skip
    s = RemoteServer(cl.svc, "localhost:0", tls=(key.read_bytes(), crt.read_bytes())).start()
    cl.cleanup.append(s.stop)
    w = RemoteWorker(f"localhost:{s.port}", ENROLL, {"pytest": cl.ex}, ca=crt.read_bytes())
    cl.cleanup.append(w.close)
    w.register()
    assert w.acquire() is None


@pytest.mark.parametrize("bad", [
    {"outcome": "SKIPPED"}, {"outcome": "WAT"}, {"cases": []}, {"revision": "0" * 40},
    {"cases": [pb.Case(id="a", path="a", outcome="passed"),
               pb.Case(id="b", path="a", outcome="failed")]},
    {"cases": [pb.Case(id="a", path="a", outcome="passed"),
               pb.Case(id="b", path="a", outcome="skipped")]},
    {"started_at": "yesterday"}, {"artifacts": [ref(b"x", "../../evil")]},
])  # fmt: skip
def test_invalid_results(cl, bad):
    cl.env.submit()
    w = cl.worker()
    a = w.acquire()
    assert code(status, w, result(a, **bad)) == "INVALID_ARGUMENT"
    assert status(w, result(a)) == "ACCEPTED"


# -- artifacts ----------------------------------------------------------------


def test_w2_corrupted_artifact(cl):
    run = cl.env.submit()
    w = cl.worker()
    a = w.acquire()
    good = ref(b"good")
    assert code(w._upload, a.lease, good, b"evil") == "INVALID_ARGUMENT"
    assert code(w._upload, a.lease, good, b"go") == "INVALID_ARGUMENT"
    assert code(w._upload, a.lease, good, b"good!!") == "INVALID_ARGUMENT"
    big = pb.ArtifactRef(name="big", digest=sha256(b""), size=MAX_ARTIFACT + 1)
    assert code(w._upload, a.lease, big, b"") == "INVALID_ARGUMENT"
    assert not list(cl.svc.artifacts.incoming.iterdir())
    # Corruption after upload is caught at completion.
    w._upload(a.lease, good, b"good")
    w._upload(a.lease, good, b"good")  # idempotent
    assert code(w._upload, a.lease, ref(b"evil"), b"evil") == "ALREADY_EXISTS"
    stored = next(cl.svc.artifacts.root.rglob("output.log"))
    stored.write_bytes(b"evil")
    req = result(a, artifacts=[good])
    assert status(w, req) == "ACCEPTED"
    assert cl.env.states(run)[a.task.id] in ("RETRY_WAIT", "READY")  # reaper may promote
    assert not cl.env.sql("SELECT 1 FROM evidence")
    assert cl.svc.artifacts.sweep(cl.store.attempt_referenced, grace=0) == 1
    assert status(w, req) == "DUPLICATE"


def test_orphans_swept_and_evidence_kept(cl):
    cl.env.submit()
    w = cl.worker()
    a = w.acquire()
    w._upload(a.lease, ref(b"x"), b"x")
    sweep = cl.svc.artifacts.sweep
    assert sweep(cl.store.attempt_referenced, grace=0) == 0  # still live
    cl.env.expire()
    until(lambda: w.run_once())
    until(lambda: w.run_once())
    assert sweep(cl.store.attempt_referenced, grace=3600) == 0
    assert sweep(cl.store.attempt_referenced, grace=0) == 1
    assert len(list(cl.svc.artifacts.root.rglob("output.log"))) == 2


def test_corrupted_source_not_executed(cl):
    run = cl.env.submit()
    w = cl.worker()
    orig = cl.svc.fetch

    def bad(r, ctx):
        for c in orig(r, ctx):
            yield pb.Chunk(data=c.data[:-1] + b"!")

    cl.svc.fetch = bad
    w.run_once()
    assert cl.ex.calls == []
    assert cl.store.get_run(run)["attempts"][0]["outcome"] == "INFRA_FAILED"


def test_real_pytest_evidence_rechecked(cl):
    cl.server.stop()
    cl.start(rechecks={"pytest": recheck})
    run = cl.env.submit()
    w = cl.worker(execs=default_executors())
    a = w.acquire()
    req = result(a)
    assert status(w, req) == "ACCEPTED"  # no events: downgraded
    assert status(w, req) == "DUPLICATE"
    assert cl.store.get_run(run)["attempts"][0]["outcome"] == "INFRA_FAILED"
    cl.background(w)
    assert cl.done(run)["verdict"] == "PASS"


# -- failure scenarios --------------------------------------------------------


def test_lost_replies_are_replayed(cl):
    run = cl.env.submit()
    w = cl.worker()
    cl.faults.update({"acquire:after": drop(), "upload:after": drop(), "complete:after": drop()})
    w.run_once()
    w.run_once()
    assert w.outcomes == ["DUPLICATE", "ACCEPTED"]
    doc = cl.done(run)
    assert [a["attempt_no"] for a in doc["attempts"]] == [1, 1]


def test_conflicting_replay(cl):
    cl.env.submit()
    w = cl.worker()
    a = w.acquire()
    w._upload(a.lease, ref(b"x"), b"x")
    req = result(a, artifacts=[ref(b"x")])
    assert status(w, req) == "ACCEPTED"
    assert status(w, req) == "DUPLICATE"
    next(cl.svc.artifacts.root.rglob("output.log")).unlink()
    assert status(w, req) == "DUPLICATE"  # judged against the stored result
    assert status(w, result(a, outcome="TEST_FAILED")) == "REJECTED"


def test_stale_completion(cl):
    run = cl.env.submit()
    old, new = cl.worker(), cl.worker(concurrency=2)
    a = old.acquire()
    cl.env.expire()
    b = until(lambda: (x := new.acquire()) and x.task.id == a.task.id and x)
    assert b.lease.fencing_token > a.lease.fencing_token
    assert old.call("RenewLease", a.lease).status == pb.RenewReply.LOST
    assert code(old._upload, a.lease, ref(b"x"), b"x") == "FAILED_PRECONDITION"
    assert status(old, result(a, outcome="TEST_FAILED")) == "REJECTED"
    assert status(new, result(b)) == "ACCEPTED"
    assert cl.env.states(run)[a.task.id] == "SUCCESS"
    assert cl.store.counts()["rejections"] == {"stale_rejected": 1}


def test_outage_past_lease_stops_execution(cl):
    cl.store.settings = Settings(lease_seconds=1.5, backoff_seconds=0)
    cl.env.submit()
    cl.ex.gate = threading.Event()
    w = cl.worker()
    th = threading.Thread(target=w.run_once)
    th.start()
    until(lambda: cl.ex.running)
    cl.server.stop(0)
    th.join(10)
    assert not th.is_alive()
    assert cl.ex.running == 0
    assert w.outcomes == []


def test_database_outage_is_retryable(cl):
    w = cl.worker(retry_budget=0.3)
    cl.env.coord.store = PgStore("host=/nonexistent user=x")
    with pytest.raises(Unavailable):
        w.acquire()
    cl.env.coord.store = cl.store
    assert w.acquire() is None


def test_cancel_real_pytest(cl):
    cl.store.settings = Settings(lease_seconds=1.5)
    cl.env.repo.write("tests/test_lighting.py",
                      "import time\ndef test_slow():\n    time.sleep(60)\n")  # fmt: skip
    run = cl.env.submit()
    w = cl.worker(execs=default_executors())
    th = threading.Thread(target=w.run_once)
    th.start()
    time.sleep(2.5)  # outlives one lease
    cl.store.cancel(run)
    th.join(15)
    assert not th.is_alive()
    doc = cl.done(run)
    assert doc["run_state"] == "CANCELED"
    assert doc["attempts"][0]["outcome"] == "CANCELED"


def test_timeout_cleans_up_and_is_not_retried(cl, tmp_path):
    pidfile = tmp_path / "pid"
    cl.env.repo.write("tests/test_lighting.py",
                      f"import os, time\ndef test_slow():\n"
                      f"    open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
                      f"    time.sleep(60)\n")  # fmt: skip

    def edit(m):
        m["checks"]["lighting-unit"]["timeout_seconds"] = 3

    cl.env.repo.edit_manifest(edit)
    h = Harness(cl.env.repo, tmp_path)
    h.policy["mode"] = "selected"
    cl.env.approval.write_text(dump(h.policy))
    cl.env.base = h.base
    run = cl.env.submit()
    cl.background(cl.worker(execs=default_executors()))
    doc = cl.done(run)
    assert doc["verdict"] == "ERROR"
    assert [a["outcome"] for a in doc["attempts"]] == ["TIMED_OUT"]
    with pytest.raises(ProcessLookupError):
        os.kill(int(pidfile.read_text()), 0)


def test_oldest_work_first(cl):
    first = cl.env.submit()
    second = cl.store.create_run(cl.env.p, "later", "x", {})
    w = cl.worker(concurrency=4)
    assert [w.acquire().lease.run_id for _ in range(4)] == [first, first, second, second]


def test_graceful_drain(cl):
    run = cl.env.submit()
    cl.ex.gate = threading.Event()
    w = cl.worker()
    th = cl.background(w)
    until(lambda: cl.ex.running)
    w.draining.set()
    until(lambda: cl.store.worker(w.id).draining)
    assert th.is_alive()
    cl.ex.gate.set()
    th.join(10)
    assert not th.is_alive()
    assert sorted(cl.env.states(run).values()) == ["READY", "SUCCESS"]


def test_drain_deadline_hands_work_back(cl):
    cl.store.settings = Settings(lease_seconds=1.5, backoff_seconds=0)
    run = cl.env.submit()
    cl.ex.gate = threading.Event()
    w = cl.worker(drain_grace=0.2)
    th = cl.background(w)
    until(lambda: cl.ex.running)
    cl.store.drain_worker(w.id)  # operator-initiated; seen on the next heartbeat
    th.join(10)
    assert not th.is_alive()
    assert cl.store.get_run(run)["attempts"][0]["outcome"] == "INFRA_FAILED"
    cl.ex.gate.set()
    cl.background(cl.worker())
    assert cl.done(run)["verdict"] == "PASS"


# -- separate processes -------------------------------------------------------


def spawn(cl, *args):
    p = subprocess.Popen([sys.executable, "-m", "tests.remote_proc", *map(str, args)], cwd=ROOT,
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)  # fmt: skip
    cl.cleanup.append(lambda: (p.kill(), p.wait(), p.stdout.close()))
    return p


@pytest.mark.parametrize("point", ["execute:before", "complete:before"])
def test_w1_kill_worker(cl, tmp_path, point):
    cl.store.settings = Settings(lease_seconds=2, backoff_seconds=0)
    run = cl.env.submit()
    marker = tmp_path / "hit"
    p = spawn(cl, "worker", point, marker, cl.addr, ENROLL)
    until(marker.exists)
    p.kill()
    p.wait()
    survivor = cl.worker(execs=default_executors())
    cl.background(survivor)
    doc = cl.done(run)
    assert doc["verdict"] == "PASS"
    first = doc["attempts"][0]
    again = next(a for a in doc["attempts"]
                 if a["task_id"] == first["task_id"] and a["attempt_no"] == 2)  # fmt: skip
    assert first["outcome"] == "EXPIRED"
    assert again["worker_id"] == survivor.id
    assert again["fencing_token"] > first["fencing_token"]


def test_coordinator_crash_and_restart(cl, tmp_path):
    cl.server.stop()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        cl.addr = f"127.0.0.1:{s.getsockname()[1]}"
    cfg = cl.env.coord.cfg
    args = (cl.store.dsn, cfg.repo, cfg.approval, cfg.state_dir, cl.addr, ENROLL)
    run = cl.env.submit()
    p = spawn(cl, "server", "complete:after", tmp_path / "hit", *args)
    assert p.stdout.readline() == "ready\n"
    w = cl.worker(execs=default_executors(), retry_budget=30)
    cl.background(w)
    assert p.wait(30) == 17  # died after committing, before replying
    p2 = spawn(cl, "server", "complete:after", tmp_path / "hit", *args)
    assert p2.stdout.readline() == "ready\n"
    doc = cl.done(run)
    assert doc["verdict"] == "PASS"
    until(lambda: len(w.outcomes) == 2)
    assert w.outcomes == ["DUPLICATE", "ACCEPTED"]
    assert len(doc["attempts"]) == 2


def test_demo():
    res = subprocess.run([sys.executable, ROOT / "examples/remote_demo.py", "--telemetry"],
                         capture_output=True, text=True, timeout=150)  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr
    assert "EXPIRED" in res.stdout
    # Separate processes contributed to one trace, and both flushed on SIGTERM.
    assert "(retry)" in res.stdout
    assert "worker.attempt" in res.stdout
    assert "Expired leases: 1" in res.stdout


def test_final_failure_and_cleanup_flag(cl):
    cl.ex.script["lighting-unit"] = ExecutionResult(Outcome.INFRA_FAILED, "dirty", final=True,
                                                    cleanup_failed=True)  # fmt: skip
    run = cl.env.submit()
    w = cl.worker(execs={"pytest": FakeExecutor(cl.ex.script)})
    while w.run_once():
        pass
    doc = cl.done(run)
    assert doc["verdict"] == "ERROR"
    assert len(doc["attempts"]) == 2
    assert "cleanup_failed" in {f["code"] for f in doc["flags"]}

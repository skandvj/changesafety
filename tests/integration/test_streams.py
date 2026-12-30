"""Redis Streams delivery against real Redis and PostgreSQL."""

import multiprocessing
import shutil
import time

import pytest

from changesafety.dispatch.devredis import dev_redis
from changesafety.dispatch.streams import GROUP, StreamDispatch, StreamSettings
from changesafety.remote.worker import capabilities
from changesafety.storage.postgres import Settings
from tests.integration.test_remote import Cluster, check_invariants, result, status, until
from tests.remote_proc import publish_and_die

pytestmark = pytest.mark.skipif(not shutil.which("redis-server"), reason="needs redis-server")
CFG = StreamSettings(publish_every=0.1, reclaim_after=0.5, reconcile_every=0.2,
                     reconcile_after=30, cooldown=0.3, publish_backoff=0)  # fmt: skip


@pytest.fixture
def rds():
    with dev_redis() as r:
        yield r


def boom(_):
    raise RuntimeError("crash")


class S(Cluster):
    def __init__(self, env, rds):
        self.rds, self.cfg = rds, CFG
        super().__init__(env)

    def start(self, port=0, **kw):
        self.d = StreamDispatch(self.store, self.rds.url, self.cfg, failpoint=self.fp)
        super().start(port, dispatch=self.d, wait=2, **kw)

    def length(self):
        return self.d.r.xlen(self.cfg.stream)

    def pending(self):
        return self.d.r.xpending(self.cfg.stream, GROUP)["pending"]


@pytest.fixture
def s(env, rds):
    c = S(env, rds)
    yield c
    for f in reversed(c.cleanup):
        f()


@pytest.fixture
def d(env, rds):
    """A dispatcher driven by hand."""
    disp = StreamDispatch(env.store, rds.url, CFG)
    disp._ensure_group()
    yield disp
    disp.stop()


def reg(env, caps=None):
    return env.store.register_worker("w", "h", caps or capabilities(env.coord.executors), 4)


def test_delivery_wakes_waiting_worker(s):
    w = s.worker()
    assert w.cfg.acquire_wait_ms == 2000
    plan = s.env.plan("soil")
    s.background(w)
    time.sleep(0.3)
    run = s.env.coord.submit(plan["plan_id"], "k", s.env.head)
    assert s.done(run)["verdict"] == "PASS"
    assert s.d.stats["delivered"] == len(plan["tasks"])
    until(lambda: s.length() == 0 and s.pending() == 0)


def test_outbox_is_transactional(env, d):
    plan = env.plan()

    def fp(name):
        if name == "create_run:before_commit":
            boom(name)

    env.store.failpoint = fp
    with pytest.raises(RuntimeError):
        env.store.create_run(plan, "k", "x", {})
    assert env.sql("SELECT * FROM outbox") == []
    env.store.failpoint = lambda _: None
    env.store.create_run(plan, "k", "x", {})
    assert d.status()["outbox_backlog"] == 2


def test_outbox_off_by_default(env):
    env.submit()
    assert env.sql("SELECT * FROM outbox") == []


@pytest.mark.parametrize(("point", "copies"), [("publish:before", 2), ("publish:after", 4)])
def test_publisher_crash(env, d, rds, point, copies):
    run = env.submit()
    p = multiprocessing.get_context("spawn").Process(
        target=publish_and_die, args=(env.store.dsn, rds.url, point))  # fmt: skip
    p.start()
    p.join(30)
    assert p.exitcode == 17
    assert d.publish() == 2
    assert d.r.xlen(CFG.stream) == copies
    w = reg(env)
    for i in range(2):
        lease, _ = d.acquire(w, str(i), 0)
        env.store.complete(lease, env.record(lease, "SUCCESS"))
        d.ack(lease)
    assert d.acquire(w, "z", 0) == (None, False)
    assert d.r.xlen(CFG.stream) == 0
    assert d.stats["stale"] == copies - 2
    assert len(env.store.get_run(run)["attempts"]) == 2
    check_invariants(env)


def test_q1_duplicate_and_lost(env, d):
    from dataclasses import replace

    d.cfg = replace(CFG, reconcile_after=0.3)
    run = env.submit()
    d.publish()
    d.r.delete(CFG.stream)  # every hint lost
    d._group = False
    w = reg(env)
    assert d.acquire(w, "a", 0) == (None, False)
    assert d.reconcile() == 0  # too early
    time.sleep(0.4)
    assert d.reconcile() == 2
    assert d.reconcile() == 0  # already pending
    d.publish()
    time.sleep(0.4)
    assert d.reconcile() == 0  # backoff doubled
    for _, f in d.r.xrange(CFG.stream):
        d.r.xadd(CFG.stream, f)
    leases = [d.acquire(w, str(i), 0)[0] for i in range(2)]
    assert d.acquire(w, "dup", 0) == (None, False)
    assert d.stats["stale"] == 2
    for lease in leases:
        env.store.complete(lease, env.record(lease, "SUCCESS"))
        d.ack(lease)
    assert env.store.get_run(run)["verdict"] == "PASS"
    check_invariants(env)


def test_dead_worker_hint_reclaimed(s):
    s.store.settings = Settings(lease_seconds=1, backoff_seconds=0)
    run = s.env.submit()
    dead = s.worker()
    a = dead.acquire()
    assert s.pending() == 1
    s.background(s.worker())
    doc = s.done(run)
    assert doc["verdict"] == "PASS"
    assert [x["outcome"] for x in doc["attempts"] if x["task_id"] == a.task.id] == [
        "EXPIRED", "SUCCESS"]  # fmt: skip
    until(lambda: s.length() == 0)


def test_crash_before_claim_and_before_ack(env, d):
    env.submit()
    d.publish()
    w1, w2 = reg(env), reg(env)
    d.failpoint = boom
    with pytest.raises(RuntimeError):
        d.acquire(w1, "a", 0)
    d.failpoint = lambda _: None
    first, _ = d.acquire(w2, "b", 0)
    time.sleep(0.6)
    second, _ = d.acquire(w2, "c", 0)  # reclaimed from w1
    assert d.stats["reclaimed"] == 1
    assert second.task_id != first.task_id
    env.store.complete(first, env.record(first, "SUCCESS"))
    d.failpoint = boom
    with pytest.raises(RuntimeError):
        d.ack(first)
    d.failpoint = lambda _: None
    time.sleep(0.6)
    for i in range(2):
        assert d.acquire(w1, f"r{i}", 0) == (None, False)
    assert d.stats["stale"] == 1
    assert d.r.xpending(CFG.stream, GROUP)["pending"] == 1  # live holder keeps its hint


def test_replayed_acquire(env, d):
    env.submit()
    d.publish()
    w = reg(env)
    assert d.acquire(w, "same", 0) == d.acquire(w, "same", 0)


def test_garbage_and_poison(env, d):
    w = reg(env)
    d.r.xadd(CFG.stream, {"junk": "1"})
    d.r.xadd(CFG.stream, {"run": "nope", "task": "nope"})
    assert d.acquire(w, "a", 0) == (None, False)
    assert (d.stats["dropped"], d.stats["stale"]) == (1, 1)
    mid = d.r.xadd(CFG.stream, {"run": "r", "task": "t"})
    d.r.xreadgroup(GROUP, "x", {CFG.stream: ">"})
    d.r.xclaim(CFG.stream, GROUP, "x", 0, [mid], idle=5000, retrycount=CFG.max_deliveries)
    assert d.acquire(w, "p", 0) == (None, False)
    assert d.stats["dropped"] == 2
    assert d.r.xlen(CFG.stream) == 0


def test_incapable_worker_passes_hint_on(env, d):
    env.submit()
    d.publish()
    other, good = reg(env, ["executor:x@1"]), reg(env)
    assert d.acquire(other, "a", 0) == (None, False)
    assert d.r.xlen(CFG.stream) == 2
    assert d.acquire(good, "b", 0)[0] is not None


def test_redis_outage_falls_back(s):
    w = s.worker()
    s.rds.stop()
    run = s.env.submit()
    s.background(w)
    assert s.done(run)["verdict"] == "PASS"
    assert s.d.stats["fallback_polls"] > 0
    assert s.d.stats["redis_errors"] > 0
    s.rds.start()
    time.sleep(0.5)
    run2 = s.env.coord.submit(s.env.p["plan_id"], "again", s.env.head)
    assert s.done(run2)["verdict"] == "PASS"
    assert s.d.stats["delivered"] >= 1


def test_publish_retries_bounded(env, d, rds):
    env.submit()
    rds.stop()
    for _ in range(CFG.max_publish_attempts):
        assert d.publish() == 0
    st = d.status()
    assert st["degraded"] == 1
    assert st["outbox_backlog"] == 0


def test_drain_and_retention(s):
    s.env.submit()
    w = s.worker()
    a = w.acquire()
    s.store.drain_worker(w.id)
    assert status(w, result(a)) == "ACCEPTED"
    assert w.acquire() is None
    assert w.draining.is_set()
    s.env.sql("UPDATE outbox SET published_at = now() - interval '2 days'")
    s.d.reconcile()
    left = s.env.sql("SELECT task_id FROM outbox")
    assert a.task.id not in [r["task_id"] for r in left]
    assert len(left) == 1


def test_many_workers(s):
    s.env.p = s.env.plan("units")
    for _ in range(4):
        s.background(s.worker())
    runs = [s.store.create_run(s.env.p, str(i), "x", {}) for i in range(4)]
    for r in runs:
        doc = s.done(r)
        assert doc["verdict"] == "PASS"
        assert len(doc["attempts"]) == len(s.env.p["tasks"])


def test_cli_with_redis():
    import subprocess
    import sys
    from pathlib import Path

    demo = Path(__file__).parents[2] / "examples/remote_demo.py"
    res = subprocess.run([sys.executable, demo, "1", "--redis", "--telemetry"], capture_output=True,
                         text=True, timeout=120)  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr
    assert "6 tasks delivered" in res.stdout
    assert "dispatch.consume" in res.stdout

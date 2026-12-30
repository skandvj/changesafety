"""Connection pooling and in-process waiting."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from fastapi.testclient import TestClient

from changesafety.coordinator.api import create_app
from changesafety.coordinator.service import Worker
from changesafety.dispatch.local import LocalDispatch
from changesafety.executors.contract import Outcome
from changesafety.remote.worker import capabilities
from changesafety.storage.postgres import Conflict, PgStore
from tests.integration.conftest import FAST
from tests.integration.test_remote import Cluster, check_invariants, until


@pytest.fixture
def pooled(env):
    store = PgStore(env.store.dsn, FAST, pool_size=3, pool_timeout=1)
    env.store = env.coord.store = store
    yield store
    store.close()


def test_connections_reused_and_bounded(env, pooled):
    pid = env.plan("units")["plan_id"]
    runs = [env.coord.submit(pid, str(i), env.head) for i in range(4)]

    def work(i):
        w = Worker(env.coord, f"w{i}")
        while any(pooled.get_run(r)["run_state"] == "RUNNING" for r in runs):
            w.run_once()

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, range(8), timeout=60))
    check_invariants(env)
    st = pooled.pool_stats()
    assert st["connections_num"] <= 3
    assert st["requests_num"] > 100


def test_errors_return_clean_connections(env, pooled):
    plan = env.plan()
    pooled.create_run(plan, "k", "x", {})

    def broken():
        with pooled.tx() as c:
            c.execute("INSERT INTO runs (run_id, plan_id, submission_key, request_digest) "
                      "VALUES ('bad', %s, 'bad', 'x')", (plan["plan_id"],))  # fmt: skip
            c.execute("SELECT 1/0")

    for _ in range(5):
        with pytest.raises(Conflict):
            pooled.create_run(plan, "k", "y", {})
        with pytest.raises(psycopg.errors.DivisionByZero):
            broken()
    assert len(env.sql("SELECT 1 FROM runs")) == 1


def test_recovers_from_killed_connections(env):
    store = PgStore(env.store.dsn, pool_size=2)
    try:
        store.counts()
        env.sql("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                "WHERE datname = current_database() AND pid <> pg_backend_pid()")  # fmt: skip
        time.sleep(0.2)
        assert store.counts()["runs"] == {}
    finally:
        store.close()


def test_exhaustion_and_outage_are_unavailable(env, pooled):
    api = TestClient(create_app(env.coord, "t" * 20),
                     headers={"Authorization": "Bearer " + "t" * 20})  # fmt: skip
    assert api.get("/v1/metrics").json()["db_pool"]["pool_max"] == 3
    with pooled.conn(), pooled.conn(), pooled.conn():
        assert api.get("/v1/metrics").status_code == 503
    down = PgStore("host=/nonexistent user=x", pool_size=1, pool_timeout=0.3)
    try:
        with pytest.raises(psycopg.OperationalError):
            down.counts()
    finally:
        down.close()


def waiter(d, wid, wait=10):
    out = []
    th = threading.Thread(target=lambda: out.append(d.acquire(wid, "r" + wid, wait)))
    th.start()
    time.sleep(0.3)
    assert th.is_alive()

    def result():
        th.join(3)
        assert not th.is_alive()
        return out[0]

    return result


def test_waiters_wake_promptly(env, pooled):
    d = LocalDispatch(pooled, recheck=60)
    caps = capabilities(env.coord.executors)
    a, b, c = (pooled.register_worker("w", "h", caps, 1) for _ in range(3))
    got = waiter(d, a)
    env.submit()
    lease, _ = got()
    assert lease.worker == a
    other, _ = d.acquire(c, "x", 0)
    got = waiter(d, b)
    pooled.drain_worker(b)
    assert got() == (None, True)
    for x in (lease, other):
        pooled.complete(x, env.record(x, Outcome.SUCCESS))
    got = waiter(d, c)
    d.halt()
    assert got() == (None, False)


def test_recheck_finds_outside_work_and_cap_holds(env):
    d = LocalDispatch(env.store, recheck=0.5, max_waiting=1)
    w = env.store.register_worker("w", "h", capabilities(env.coord.executors), 1)
    got = waiter(d, w)
    t = time.monotonic()
    assert d.acquire(w, "overflow", 10) == (None, False)
    assert time.monotonic() - t < 1
    env.p = env.plan()
    PgStore(env.store.dsn).create_run(env.p, "k", "x", {})  # another process
    assert got()[0] is not None


def test_remote_workers_with_pool_and_wait(env, pooled):
    cl = Cluster(env)
    cl.server.stop()
    cl.start(dispatch=LocalDispatch(pooled))
    try:
        ws = [cl.worker(concurrency=2) for _ in range(2)]
        ths = [cl.background(w) for w in ws]
        run = env.submit("units")
        assert cl.done(run)["verdict"] == "PASS"
        until(lambda: all(not w._active for w in ws))
        time.sleep(0.2)
        for w in ws:
            w.draining.set()
        for th in ths:
            th.join(3)
            assert not th.is_alive()
    finally:
        for f in reversed(cl.cleanup):
            f()

"""Coordination acceptance tests against real PostgreSQL."""

import multiprocessing
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from changesafety.coordinator.service import Worker
from changesafety.executors.contract import Outcome
from changesafety.storage.postgres import CLAIM_SQL, Conflict, PgStore, Settings, connect, migrate

S, F, I = Outcome.SUCCESS, Outcome.TEST_FAILED, Outcome.INFRA_FAILED  # noqa: E741


def test_migrations_idempotent(dsn):
    assert migrate(dsn) == []


def test_happy_path(env):
    run = env.submit("soil")
    env.drain()
    doc = env.store.get_run(run)
    assert (doc["run_state"], doc["verdict"]) == ("PASSED", "PASS")
    assert [t["task_id"] for t in doc["tasks"]] == [t["id"] for t in env.p["tasks"]]
    assert env.fake.calls.index("irrigation-unit") < env.fake.calls.index("irrigation-integration")


def test_idempotent_submission(env):
    pid = env.plan()["plan_id"]
    with ThreadPoolExecutor(6) as pool:
        ids = set(pool.map(lambda _: env.coord.submit(pid, "k", env.head), range(6)))
    assert len(ids) == 1
    with pytest.raises(Conflict):
        env.coord.submit(pid, "k", None)


def test_d1_concurrent_claims(env):
    env.submit("units")  # 5 ready tasks
    barrier = threading.Barrier(10)

    def grab(i):
        barrier.wait()
        return env.store.claim(f"w{i}")

    with ThreadPoolExecutor(10) as pool:
        leases = [x for x in pool.map(grab, range(10)) if x]
    assert len(leases) == 5
    assert len({x.task_id for x in leases}) == 5


def test_claim_skips_locked_row(env):
    env.submit()
    with connect(env.store.dsn) as c, c.transaction():
        held = c.execute(CLAIM_SQL).fetchone()
        other = env.store.claim("w2")
        assert other.task_id != held["task_id"]
        assert env.store.claim("w3") is None


def test_d2_stale_holder(env):
    run = env.submit()
    old = env.store.claim("w1")
    env.expire()
    assert env.store.heartbeat(old) == "lost"
    assert env.store.complete(old, env.record(old, S)) == "rejected"
    assert env.store.reap() == 1
    env.store.reap()
    new = env.store.claim("w2")
    while new.task_id != old.task_id:
        new = env.store.claim("w2")
    assert new.token > old.token
    assert env.store.complete(old, env.record(old, F)) == "rejected"
    assert env.store.complete(new, env.record(new, S)) == "accepted"
    assert env.states(run)[old.task_id] == "SUCCESS"


def _die(dsn, point, lease, rec):
    def fp(name):
        if name == point:
            os._exit(17)

    PgStore(dsn, failpoint=fp).complete(lease, rec)


@pytest.mark.parametrize(("point", "committed"), [("complete:before_commit", False),
                                                  ("complete:after_commit", True)])  # fmt: skip
def test_d3_crash_around_commit(env, point, committed):
    run = env.submit()
    lease = env.store.claim("w1")
    rec = env.record(lease, S)
    p = multiprocessing.get_context("spawn").Process(
        target=_die, args=(env.store.dsn, point, lease, rec)
    )
    p.start()
    p.join(30)
    assert p.exitcode == 17
    assert (env.states(run)[lease.task_id] == "SUCCESS") is committed
    assert len(env.sql("SELECT * FROM evidence")) == int(committed)
    # A fresh coordinator carries on.
    assert PgStore(env.store.dsn).complete(lease, rec) == ("duplicate" if committed else "accepted")


def test_d4_replay(env):
    env.submit()
    lease = env.store.claim("w1")
    rec = env.record(lease, S)
    assert env.store.complete(lease, rec) == "accepted"
    assert env.store.complete(lease, rec) == "duplicate"
    assert env.store.complete(lease, {**rec, "outcome": "TEST_FAILED"}) == "rejected"
    assert len(env.sql("SELECT * FROM evidence")) == 1


def test_d5_failed_prerequisite(env):
    run = env.submit("irrigation")
    assert env.states(run)["irrigation-integration"] == "BLOCKED"
    env.fake.script["irrigation-unit"] = F
    env.drain()
    assert env.states(run)["irrigation-integration"] == "SKIPPED"
    assert env.store.get_run(run)["verdict"] == "FAIL"
    assert env.fake.calls.count("irrigation-unit") == 1


def test_d5_cancel(env):
    run = env.submit("irrigation")
    lease = env.store.claim("w1")
    env.store.cancel(run)
    assert env.store.heartbeat(lease) == "cancel"
    assert env.store.get_run(run)["run_state"] == "RUNNING"
    env.expire()
    env.store.reap()
    doc = env.store.get_run(run)
    assert (doc["run_state"], doc["verdict"]) == ("CANCELED", "INCONCLUSIVE")
    assert set(env.states(run).values()) == {"CANCELED"}


def test_failure_outranks_cancel(env):
    run = env.submit()
    lease = env.store.claim("w1")
    env.store.complete(lease, env.record(lease, F))
    env.store.cancel(run)
    assert env.store.get_run(run)["run_state"] == "FAILED"


def test_d6_clock_read_after_lock(env):
    env.submit()
    lease = env.store.claim("w1")
    env.sql("UPDATE tasks SET lease_until = clock_timestamp() + interval '1 second' "
            "WHERE lease_until IS NOT NULL")  # fmt: skip
    with connect(env.store.dsn) as c, ThreadPoolExecutor(1) as pool:
        with c.transaction():
            c.execute("SELECT 1 FROM tasks WHERE task_id = %s FOR UPDATE", (lease.task_id,))
            fut = pool.submit(env.store.heartbeat, lease)
            time.sleep(1.5)  # the waiter's transaction began before expiry
        assert fut.result(10) == "lost"


def test_bounded_retries(env):
    run = env.submit()
    env.fake.script["lighting-unit"] = I
    env.drain()
    assert env.fake.calls.count("lighting-unit") == 3
    assert env.store.get_run(run)["verdict"] == "ERROR"


def test_retry_then_success_and_no_timeout_retry(env):
    run = env.submit()
    lease = env.store.claim("w1")
    env.store.complete(lease, env.record(lease, I))
    other = env.store.claim("w1")
    env.store.complete(other, env.record(other, Outcome.TIMED_OUT))
    env.drain()
    st = env.states(run)
    assert (st[lease.task_id], st[other.task_id]) == ("SUCCESS", "TIMED_OUT")


def test_backoff_delays_retry(env):
    env.store.settings = Settings(backoff_seconds=60)
    run = env.submit()
    lease = env.store.claim("w1")
    env.store.complete(lease, env.record(lease, I))
    env.store.reap()
    assert env.states(run)[lease.task_id] == "RETRY_WAIT"


def test_exhausted_leases(env):
    run = env.submit()
    for _ in range(3):
        env.store.reap()
        while env.store.claim("dead"):
            pass
        env.expire()
        env.store.reap()
    assert env.store.get_run(run)["verdict"] == "ERROR"


def test_invalid_artifact_rejected(env):
    run = env.submit()
    lease = env.store.claim("w1")
    rec = env.record(lease, S)
    rec["artifacts"] = [{"path": "../../x", "bytes": 1, "digest": "sha256:0"}]
    env.coord.complete(lease, rec)
    assert env.states(run)[lease.task_id] == "RETRY_WAIT"


def test_untrusted_and_revoked(env):
    pid = env.plan()["plan_id"]
    run = env.coord.submit(pid, "a", None)
    assert env.store.get_run(run)["verdict"] == "INCONCLUSIVE"
    run = env.coord.submit(pid, "b", env.head)
    env.policy["policy_version"] = "2"
    env.save()
    env.drain()
    assert set(env.states(run).values()) == {"REFUSED"}
    assert env.fake.calls == []
    with pytest.raises(Conflict, match="stale"):
        env.coord.submit(pid, "c", env.head)


def test_empty_run_finalizes(env):
    pid = env.coord.create_plan(env.base, env.base)["plan_id"]
    run = env.coord.submit(pid, "k", None)
    assert env.store.get_run(run)["run_state"] == "INCONCLUSIVE"


def test_constraints(env):
    env.submit()
    with pytest.raises(psycopg.errors.CheckViolation):
        env.sql("UPDATE tasks SET state = 'LEASED'")
    with pytest.raises(psycopg.errors.CheckViolation):
        env.sql("UPDATE runs SET state = 'PASSED'")


def test_many_workers_and_cancels(env):
    pid = env.plan("units")["plan_id"]
    runs = [env.coord.submit(pid, str(i), env.head) for i in range(6)]

    def work(i):
        w = Worker(env.coord, f"w{i}")
        for _ in range(200):
            if not w.run_once():
                if all(env.store.get_run(r)["run_state"] != "RUNNING" for r in runs):
                    return
                time.sleep(0.02)

    with ThreadPoolExecutor(5) as pool:
        futs = [pool.submit(work, i) for i in range(4)]
        futs.append(pool.submit(env.store.cancel, runs[-1]))
        for f in futs:
            f.result(60)
    assert [env.store.get_run(r)["verdict"] for r in runs[:5]] == ["PASS"] * 5
    assert env.store.get_run(runs[5])["run_state"] in ("CANCELED", "PASSED")

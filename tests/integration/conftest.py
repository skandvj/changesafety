import os
import shutil
import time
import uuid
from pathlib import Path

import pytest

from changesafety.coordinator.service import Config, Coordinator, Worker
from changesafety.executors.contract import ExecutionResult
from changesafety.executors.runner import now, task_record
from changesafety.storage.devdb import dev_cluster
from changesafety.storage.postgres import PgStore, Settings, connect, migrate
from tests.harness import FakeExecutor, Harness
from tests.helpers import Repo, dump, gh, greenhouse_files

FAST = Settings(lease_seconds=30, max_attempts=3, backoff_seconds=0)


@pytest.fixture(scope="session")
def cluster():
    if dsn := os.environ.get("CHANGESAFETY_TEST_DSN"):
        yield dsn
    elif shutil.which("initdb"):
        with dev_cluster() as dsn:
            yield dsn
    else:
        pytest.skip("PostgreSQL binaries not installed")


@pytest.fixture
def dsn(cluster):
    name = f"t{uuid.uuid4().hex}"
    with connect(cluster) as c:
        c.execute(f"CREATE DATABASE {name}")
    d = f"{cluster} dbname={name}"
    migrate(d)
    yield d
    with connect(cluster) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


class Env:
    def __init__(self, dsn, tmp):
        self.repo = Repo(tmp / "repo")
        self.repo.files = greenhouse_files()
        h = Harness(self.repo, tmp)
        self.base, self.policy = h.base, h.policy
        self.approval = tmp / "approval.yaml"
        self.save()
        self.store = PgStore(dsn, FAST)
        self.fake = FakeExecutor()
        self.coord = Coordinator(Config(self.repo.path, self.approval, tmp / "state"),
                                 self.store, {"pytest": self.fake})  # fmt: skip
        self.worker = Worker(self.coord, "w1")

    def save(self):
        self.approval.write_text(dump(self.policy))

    def plan(self, module="lighting"):
        self.repo.append(gh(module))
        self.head = self.repo.commit(self.base)
        return self.coord.create_plan(self.base, self.head)

    def submit(self, module="lighting"):
        self.p = self.plan(module)
        return self.coord.submit(self.p["plan_id"], uuid.uuid4().hex, self.head)

    def drain(self):
        while self.worker.run_once():
            pass

    def record(self, lease, outcome):
        plan = self.store.plan_for_run(lease.run_id)
        return task_record(plan["tasks"][lease.position], ExecutionResult(outcome, "x"),
                           lease.run_id, plan["inputs"]["head"], lease.position, lease.attempt,
                           now(), time.monotonic(), Path(), "")  # fmt: skip

    def sql(self, q, *args):
        with connect(self.store.dsn) as c:
            cur = c.execute(q, args)
            return cur.fetchall() if cur.description else cur.rowcount

    def expire(self):
        self.sql("UPDATE tasks SET lease_until = clock_timestamp() - interval '1 second' "
                 "WHERE lease_until IS NOT NULL")  # fmt: skip

    def states(self, run):
        return {t["task_id"]: t["state"] for t in self.store.get_run(run)["task_states"]}


@pytest.fixture
def env(dsn, tmp_path):
    return Env(dsn, tmp_path)

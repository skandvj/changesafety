"""R3B: PostgreSQL polling versus Redis Streams delivery on the same workload."""

import platform
import random
import resource
import statistics
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

from changesafety.coordinator.service import Config, Coordinator
from changesafety.dispatch.devredis import dev_redis
from changesafety.dispatch.streams import StreamDispatch
from changesafety.executors.runner import now
from changesafety.remote import worker_pb2 as pb
from changesafety.remote.server import RemoteServer, WorkerService
from changesafety.remote.worker import RemoteWorker
from changesafety.storage import postgres
from changesafety.storage.devdb import dev_cluster
from changesafety.storage.postgres import PgStore, connect, migrate
from tests.helpers import Repo, dump, gh, greenhouse_files
from tests.r1b import FakeExecutor, Harness

TOKEN = "b" * 32
WORKERS, TRIALS = 4, 3


class LocalWake:
    """Control arm: the server waits in memory and claims from PostgreSQL."""

    def __init__(self, store: PgStore) -> None:
        self.store, self.cv, self.halted = store, threading.Condition(), False
        self.stats: Counter[str] = Counter()

    def poke(self) -> None:
        with self.cv:
            self.cv.notify_all()

    def acquire(self, worker: str, rid: str, wait: float) -> Any:
        end = time.monotonic() + wait
        while True:
            got = self.store.claim_for(worker, rid)
            if got[0] or got[1] or self.halted or time.monotonic() >= end:
                return got
            with self.cv:
                self.cv.wait(0.5)

    def ack(self, _: Any) -> None:
        self.poke()

    def halt(self) -> None:
        self.halted = True
        self.poke()

    def start(self) -> None:
        pass

    def stop(self) -> None:
        pass


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[round(p * (len(xs) - 1))]


def cpu() -> float:
    u = resource.getrusage(resource.RUSAGE_SELF)
    return u.ru_utime + u.ru_stime


def main() -> None:
    with tempfile.TemporaryDirectory() as d, dev_cluster() as dsn, dev_redis() as rds:
        tmp = Path(d).resolve()
        repo = Repo(tmp / "r")
        repo.files = greenhouse_files()
        h = Harness(repo, tmp)
        (tmp / "a.yaml").write_text(dump(h.policy))
        migrate(dsn)
        ex = {"pytest": FakeExecutor()}
        repo.append(gh("units"))
        head = repo.commit(h.base)
        cfg = Config(repo.path, tmp / "a.yaml", tmp / "s")
        plan = Coordinator(cfg, PgStore(dsn), ex).create_plan(h.base, head)
        db = connect(dsn)

        def trial(arm: str, tag: str) -> dict[str, Any]:
            store = PgStore(dsn)
            disp: Any = None
            poll = 0.5
            if arm == "poll-50ms":
                poll = 0.05
            elif arm == "redis":
                disp = StreamDispatch(store, rds.url)
            elif arm == "local-wake":
                disp = LocalWake(store)
            svc = WorkerService(Coordinator(cfg, store, ex), TOKEN, poll=poll, dispatch=disp)
            server = RemoteServer(svc).start()
            stop, errors = threading.Event(), []

            def work() -> None:
                w = RemoteWorker(f"127.0.0.1:{server.port}", TOKEN, ex)
                w.register()
                try:
                    while not stop.is_set():
                        t = time.monotonic()
                        a = w.acquire()
                        if a is None:
                            if not (disp and time.monotonic() - t > 4):
                                stop.wait(w.poll)
                            continue
                        w.call("RenewLease", a.lease)
                        w.call("CompleteAttempt", pb.CompleteRequest(
                            lease=a.lease, revision=a.revision, outcome="SUCCESS", reason="ok",
                            exit_code=0, collected=1, started_at=now(), finished_at=now(),
                            cases=[pb.Case(id="t", path="t", outcome="passed")]))  # fmt: skip
                except Exception as exc:
                    errors.append(exc)
                finally:
                    w.close()

            def submit(key: str) -> str:
                run = store.create_run(plan, f"{tag}-{key}", "x", {})
                if arm == "local-wake":
                    disp.poke()
                return run

            def finish(runs: list[str]) -> None:
                while db.execute("SELECT 1 FROM runs WHERE run_id = ANY(%s) "
                                 "AND state = 'RUNNING'", (runs,)).fetchone():  # fmt: skip
                    time.sleep(0.01)

            threads = [threading.Thread(target=work) for _ in range(WORKERS)]
            for t in threads:
                t.start()
            finish([submit("warm")])
            time.sleep(0.5)
            c0, u0 = postgres.connections, cpu()
            time.sleep(3)
            idle, idle_cpu = (postgres.connections - c0) / 3, (cpu() - u0) / 3

            rng = random.Random(7)
            c0, u0 = postgres.connections, cpu()
            sparse = []
            for i in range(8):
                time.sleep(rng.uniform(0.1, 0.7))
                sparse.append(submit(f"s{i}"))
                finish(sparse[-1:])
            lag = [float(r["ms"]) for r in db.execute(
                "SELECT extract(epoch FROM min(a.started_at) - r.created_at)*1000 ms "
                "FROM runs r JOIN attempts a USING (run_id) WHERE run_id = ANY(%s) "
                "GROUP BY r.run_id, r.created_at", (sparse,))]  # fmt: skip
            t0 = time.perf_counter()
            finish([submit(f"b{i}") for i in range(10)])
            rate = 10 * len(plan["tasks"]) / (time.perf_counter() - t0)
            out = {"idle": idle, "idle_cpu": idle_cpu, "lag": lag, "rate": rate,
                   "conns": postgres.connections - c0, "cpu": cpu() - u0,
                   "errors": len(errors)}  # fmt: skip
            stop.set()
            if disp:
                disp.halt()
            for t in threads:
                t.join()
            server.stop()
            return out

        print(f"# {platform.platform()} Python {platform.python_version()}")
        print(f"# {WORKERS} workers, no-op tasks, {len(plan['tasks'])} per run, {TRIALS} trials")
        print("# lag = run creation to first claim, 8 spaced runs per trial; "
              "rate = 10 queued runs")  # fmt: skip
        arms = ["poll-500ms", "poll-50ms", "local-wake", "redis"]
        res: dict[str, list[dict[str, Any]]] = {a: [] for a in arms}
        for i in range(TRIALS):
            for a in arms:
                res[a].append(trial(a, f"{a}{i}"))
        for a in arms:
            rs = res[a]
            lag = [x for r in rs for x in r["lag"]]

            def med(k: str, rs: list[dict[str, Any]] = rs) -> float:
                return statistics.median(r[k] for r in rs)

            print(f"{a:<11} lag_ms p50={pct(lag, .5):.0f} p95={pct(lag, .95):.0f} "
                  f"tasks_per_s={[round(r['rate']) for r in rs]} "
                  f"idle_db_conns_per_s={med('idle'):.0f} idle_cpu={med('idle_cpu') * 100:.1f}% "
                  f"busy_db_conns={med('conns'):.0f} busy_cpu_s={med('cpu'):.2f} "
                  f"errors={sum(r['errors'] for r in rs)}")  # fmt: skip
        db.close()


if __name__ == "__main__":
    main()

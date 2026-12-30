"""Remote worker measurements: 1, 2, and 4 worker processes running real pytest over gRPC."""

import platform
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from changesafety.coordinator.service import Config, Coordinator
from changesafety.executors.pytest_executor import default_executors, recheck
from changesafety.remote.server import RemoteServer, WorkerService
from changesafety.remote.worker import RemoteWorker
from changesafety.storage.devdb import dev_cluster
from changesafety.storage.postgres import PgStore, connect, migrate
from tests.harness import Harness
from tests.helpers import Repo, dump, gh, greenhouse_files

TOKEN = "b" * 32
RUNS, TRIALS = 4, 3


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(p * (len(xs) - 1)))]


def main() -> None:
    with tempfile.TemporaryDirectory() as d, dev_cluster() as dsn:
        tmp = Path(d).resolve()
        repo = Repo(tmp / "r")
        repo.files = greenhouse_files()
        h = Harness(repo, tmp)
        (tmp / "a.yaml").write_text(dump(h.policy))
        migrate(dsn)
        store = PgStore(dsn)
        coord = Coordinator(Config(repo.path, tmp / "a.yaml", tmp / "s"), store,
                            default_executors())  # fmt: skip
        repo.append(gh("units"))
        head = repo.commit(h.base)
        plan = coord.create_plan(h.base, head)
        svc = WorkerService(coord, TOKEN, poll=0.05, rechecks={"pytest": recheck})
        server = RemoteServer(svc).start()
        addr = f"127.0.0.1:{server.port}"

        def batch(tag: str, n: int) -> tuple[float, list[str]]:
            t = time.perf_counter()
            runs = [store.create_run(plan, f"{tag}-{i}", "x", {}) for i in range(n)]
            with connect(dsn) as c:
                while c.execute("SELECT 1 FROM runs WHERE state = 'RUNNING'").fetchone():
                    time.sleep(0.02)
            return time.perf_counter() - t, runs

        print(f"# {platform.platform()} {platform.machine()} Python {platform.python_version()}")
        print(f"# {RUNS} runs x {len(plan['tasks'])} real pytest tasks per trial, "
              f"{TRIALS} trials, 1 warm-up run, one task at a time per worker")  # fmt: skip
        total = RUNS * len(plan["tasks"])
        for n in (1, 2, 4):
            procs = [subprocess.Popen([sys.executable, "-m", "benchmarks.remote_workers", addr])
                     for _ in range(n)]  # fmt: skip
            try:
                while len([w for w in store.list_workers() if w["state"] == "ACTIVE"]) < n:
                    time.sleep(0.05)
                batch(f"warm{n}", 1)
                rates, lat, e2e, errors = [], [], [], 0
                for i in range(TRIALS):
                    dt, runs = batch(f"{n}-{i}", RUNS)
                    rates.append(total / dt)
                    with connect(dsn) as c:
                        for r in c.execute(
                            "SELECT extract(epoch FROM finished_at - started_at)*1000 ms, outcome "
                            "FROM attempts WHERE run_id = ANY(%s)", (runs,)):  # fmt: skip
                            lat.append(float(r["ms"]))
                            errors += r["outcome"] != "SUCCESS"
                        e2e += [float(r["ms"]) for r in c.execute(
                            "SELECT extract(epoch FROM finished_at - created_at)*1000 ms "
                            "FROM runs WHERE run_id = ANY(%s)", (runs,))]  # fmt: skip
                print(f"workers={n} tasks_per_s={[round(r, 1) for r in rates]} "
                      f"median={statistics.median(rates):.1f} "
                      f"attempt_ms p50={pct(lat, .5):.0f} p95={pct(lat, .95):.0f} "
                      f"run_ms p50={pct(e2e, .5):.0f} p95={pct(e2e, .95):.0f} "
                      f"errors={errors}")  # fmt: skip
            finally:
                for p in procs:
                    p.terminate()
                for p in procs:
                    p.wait(30)
                with connect(dsn) as c:
                    c.execute("UPDATE workers SET state = 'DRAINING'")

        w = RemoteWorker(addr, TOKEN, default_executors())
        w.register()
        idle = []
        for _ in range(200):
            t = time.perf_counter()
            w.acquire()
            idle.append((time.perf_counter() - t) * 1000)
        print(f"idle acquire_ms p50={pct(idle, 0.5):.1f} p95={pct(idle, 0.95):.1f} (200 calls)")
        w.close()
        server.stop()
        u = resource.getrusage(resource.RUSAGE_SELF)
        mb = u.ru_maxrss / (1e6 if sys.platform == "darwin" else 1e3)
        print(f"coordinator cpu_s={u.ru_utime + u.ru_stime:.1f} max_rss_mb={mb:.0f}")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        RemoteWorker(sys.argv[1], TOKEN, default_executors()).serve()
    else:
        main()

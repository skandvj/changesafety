"""Cost of telemetry: per call, per local run, and per coordinated task."""

import platform
import statistics
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from benchmarks.pool import TOKEN, cpu
from changesafety import telemetry as tel
from changesafety.coordinator.service import Config, Coordinator
from changesafety.dispatch.local import LocalDispatch
from changesafety.remote.server import RemoteServer, WorkerService
from changesafety.remote.worker import RemoteWorker
from changesafety.storage.devdb import dev_cluster
from changesafety.storage.postgres import PgStore, connect, migrate
from changesafety.telemetry.otel import to_file
from tests.harness import FakeExecutor, Harness
from tests.helpers import Repo, dump, gh, greenhouse_files

TRIALS, RUNS, LOCAL = 8, 30, 5


def per_call(fn: Callable[[], object], n: int = 3_000) -> float:
    t = time.perf_counter()
    for _ in range(n):
        fn()
    return (time.perf_counter() - t) / n * 1e6


def one_span() -> None:
    with tel.span("x", run_id="run-0", attempt=1):
        pass


def main() -> None:
    with tempfile.TemporaryDirectory() as d, dev_cluster() as dsn:
        tmp = Path(d).resolve()
        repo = Repo(tmp / "r")
        repo.files = greenhouse_files()
        h = Harness(repo, tmp)
        (tmp / "a.yaml").write_text(dump(h.policy))
        migrate(dsn)
        ex = {"pytest": FakeExecutor()}
        repo.append(gh("units"))
        h.head = repo.commit(h.base)
        cfg = Config(repo.path, tmp / "a.yaml", tmp / "s")
        store = PgStore(dsn, pool_size=10)
        coord = Coordinator(cfg, store, ex)
        plan = coord.create_plan(h.base, h.head)
        n = len(plan["tasks"])
        db = connect(dsn)
        disp = LocalDispatch(store)
        server = RemoteServer(WorkerService(coord, TOKEN, dispatch=disp)).start()
        w = RemoteWorker(f"127.0.0.1:{server.port}", TOKEN, ex, concurrency=4)
        w.register()
        th = threading.Thread(target=w.serve)
        th.start()

        def batch(tag: str, runs: int = RUNS) -> tuple[float, float]:
            t, u = time.perf_counter(), cpu()
            ids = [store.create_run(plan, f"{tag}-{i}", "x", {}) for i in range(runs)]
            while db.execute("SELECT 1 FROM runs WHERE run_id = ANY(%s) AND state = 'RUNNING'",
                             (ids,)).fetchone():  # fmt: skip
                time.sleep(0.01)
            return runs * n / (time.perf_counter() - t), (cpu() - u) / (runs * n) * 1000

        def local() -> float:
            t = time.perf_counter()
            for _ in range(LOCAL):
                h.run()
            return (time.perf_counter() - t) * 1000 / LOCAL

        out = tmp / "t.jsonl"
        backend = to_file("bench", str(out))
        arms = {"off": None, "on": backend}
        res: dict[str, list[tuple[float, ...]]] = {a: [] for a in arms}
        batch("warm", 2)
        local()
        for i in range(TRIALS):
            for a in list(arms)[:: -1 if i % 2 else 1]:  # alternate which arm goes first
                tel.install(arms[a])
                with tel.adopt(tel.run_context("run-0")):
                    s = per_call(one_span)
                    m = per_call(lambda: tel.record("attempts", outcome="SUCCESS",
                                                    executor="pytest"))  # fmt: skip
                backend.traces.force_flush()
                res[a].append((s, m, local(), *batch(f"{a}{i}")))
        tel.install(None)
        backend.shutdown()
        w.abandon()
        disp.halt()
        th.join()
        w.close()
        server.stop()
        store.close()
        db.close()

        print(f"# {platform.platform()} Python {platform.python_version()}")
        print(f"# {TRIALS} alternating trials, file export, {n} no-op tasks per run")
        print(f"# local: mean of {LOCAL} runs per trial")
        print(f"# coordinated: one gRPC worker with 4 slots, {RUNS} queued runs per trial")
        names = ["span_us", "metric_us", "local_run_ms", "tasks_per_s", "cpu_ms_per_task"]
        for k, name in enumerate(names):
            for a in arms:
                xs = [r[k] for r in res[a]]
                print(f"{name:<16} {a:<4} median={statistics.median(xs):.2f} "
                      f"min={min(xs):.2f} max={max(xs):.2f}")  # fmt: skip


if __name__ == "__main__":
    main()

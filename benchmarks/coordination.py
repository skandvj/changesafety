"""Synthetic coordination measurements: query plans and claim/complete throughput."""

import sys
import tempfile
import threading
import time
from pathlib import Path

from changesafety.executors.contract import ExecutionResult, Outcome
from changesafety.executors.runner import now, task_record
from changesafety.storage.devdb import dev_cluster
from changesafety.storage.postgres import CLAIM_SQL, EXPIRED_SQL, PgStore, connect, migrate
from tests.harness import Harness
from tests.helpers import Repo, gh, greenhouse_files


def main() -> None:
    with tempfile.TemporaryDirectory() as d, dev_cluster() as dsn:
        repo = Repo(Path(d) / "r")
        repo.files = greenhouse_files()
        h = Harness(repo, Path(d))
        repo.append(gh("units"))
        plan = h.plan()
        migrate(dsn)
        store = PgStore(dsn)
        store.put_plan(plan)

        def drain() -> None:
            while lease := store.claim("w"):
                rec = task_record(plan["tasks"][lease.position],
                                  ExecutionResult(Outcome.SUCCESS, ""), lease.run_id, h.head,
                                  lease.position, lease.attempt, now(), time.monotonic(),
                                  Path(), "")  # fmt: skip
                store.complete(lease, rec)

        print(f"# {len(plan['tasks'])} no-op tasks per run, 40 runs per trial, one trial each")
        for n in (1, 2, 4, 8):
            for i in range(40):
                store.create_run(plan, f"{n}-{i}", "x", {})
            t = time.perf_counter()
            threads = [threading.Thread(target=drain) for _ in range(n)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            drain()
            dt = time.perf_counter() - t
            total = 40 * len(plan["tasks"])
            print(f"workers={n} tasks={total} seconds={dt:.2f} tasks_per_s={total / dt:.0f}")

        with connect(dsn) as c:
            c.execute("""INSERT INTO runs (run_id, plan_id, submission_key, request_digest)
                         SELECT 'bulk'||g, %s, 'bulk'||g, 'x' FROM generate_series(1, 2000) g""",
                      (plan["plan_id"],))  # fmt: skip
            c.execute("""INSERT INTO tasks (run_id, task_id, position, state, max_attempts,
                                            lease_owner, lease_until)
                SELECT 'bulk'||r, 't'||i, i,
                  CASE WHEN i = 0 AND r <= 20 THEN 'READY'
                       WHEN i = 1 AND r <= 20 THEN 'RUNNING' ELSE 'SUCCESS' END, 3,
                  CASE WHEN i = 1 AND r <= 20 THEN 'w' END,
                  CASE WHEN i = 1 AND r <= 20 THEN now() END
                FROM generate_series(1, 2000) r, generate_series(0, 49) i""")
            c.execute("ANALYZE tasks")
            print("\n# 100,000 synthetic task rows: 20 READY, 20 RUNNING")
            for sql in (CLAIM_SQL, EXPIRED_SQL):
                print(sql)
                for row in c.execute(("EXPLAIN (ANALYZE, COSTS OFF) " + sql).encode()):
                    print("  " + row["QUERY PLAN"])
    sys.stdout.flush()


if __name__ == "__main__":
    main()

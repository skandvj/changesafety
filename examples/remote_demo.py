"""Run remote gRPC workers, kill one mid-task, and watch another take over.

Usage: python examples/remote_demo.py [WORKERS] [--redis]
"""

import contextlib
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from coordinator_demo import CLI, SOURCE, call, git  # noqa: E402

from changesafety.dispatch.devredis import dev_redis  # noqa: E402
from changesafety.storage.devdb import dev_cluster  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(fn, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if value := fn():
                return value
        except urllib.error.URLError:
            pass
        time.sleep(0.1)
    sys.exit("timed out")


def main():
    args = [a for a in sys.argv[1:] if a != "--redis"]
    use_redis = "--redis" in sys.argv
    count = int(args[0]) if args else 2
    with (tempfile.TemporaryDirectory() as tmp, dev_cluster() as dsn,
          dev_redis() if use_redis else contextlib.nullcontext() as rds):
        tmp = Path(tmp)
        repo, approval = tmp / "repo", tmp / "approval.yaml"
        shutil.copytree(SOURCE, repo)
        # Slow the tests a little so there is time to interrupt one.
        (repo / "tests/conftest.py").write_text(
            "import time, pytest\n\n@pytest.fixture(scope='session', autouse=True)\n"
            "def pause():\n    time.sleep(1.5)\n")
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        with (repo / "src/greenhouse/units.py").open("a") as f:
            f.write("\n# edited\n")
        git(repo, "commit", "-qam", "edit")
        head = git(repo, "rev-parse", "HEAD")
        approval.write_text(subprocess.check_output(
            [*CLI, "approval-template", "--repo", repo, "--base", "HEAD~1", "--head", "HEAD"], text=True))

        token, enroll = secrets.token_hex(16), secrets.token_hex(16)
        base_env = {k: v for k, v in os.environ.items() if not k.startswith("CHANGESAFETY_")}
        env = {**base_env, "CHANGESAFETY_DSN": dsn, "CHANGESAFETY_API_TOKEN": token,
               "CHANGESAFETY_WORKER_TOKEN": enroll}
        if rds:
            env["CHANGESAFETY_REDIS_URL"] = rds.url
        port, addr = free_port(), f"127.0.0.1:{free_port()}"
        subprocess.run([*CLI, "migrate"], env=env, check=True)
        quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        server = subprocess.Popen([*CLI, "serve", "--repo", repo, "--approval", approval,
                                   "--state-dir", tmp / "state", "--port", str(port),
                                   "--grpc", addr, "--lease-seconds", "3", *(["--redis"] if rds else [])], env=env, **quiet)
        workers = {}
        try:
            wait_for(lambda: call(port, token, "/healthz"))
            for i in range(count):
                # Workers get only their own token: no database, repository, or approval file.
                workers[f"w{i + 1}"] = subprocess.Popen(
                    [*CLI, "remote-worker", "--coordinator", addr, "--name", f"w{i + 1}"],
                    env={**base_env, "CHANGESAFETY_WORKER_TOKEN": enroll}, **quiet)
            listed = wait_for(lambda: (ws := call(port, token, "/v1/workers")) and len(ws) == count and ws)
            names = {w["worker_id"]: w["name"] for w in listed}
            print(f"{count} remote worker(s) connected over gRPC")

            plan = call(port, token, "/v1/plans", {"base": "HEAD~1", "head": "HEAD"})
            run = call(port, token, "/v1/runs", {"plan_id": plan["plan_id"], "trust_head": head},
                       **{"Idempotency-Key": "demo"})["run_id"]

            def doc():
                return call(port, token, f"/v1/runs/{run}")

            if count > 1:
                busy = wait_for(lambda: next(
                    (t for t in doc()["task_states"] if t["state"] == "RUNNING"), None))
                victim = names[busy["lease_owner"]]
                workers.pop(victim).kill()
                print(f"killed {victim} while it was running {busy['task_id']}")

            final = wait_for(lambda: (d := doc())["run_state"] != "RUNNING" and d, 120)
            for a in final["attempts"]:
                print(f"  {names[a['worker_id']]:<3} attempt {a['attempt_no']}  token {a['fencing_token']}"
                      f"  {a['outcome']:<8} {a['task_id']}")
            if rds:
                m = call(port, token, "/v1/metrics")["dispatch"]
                print(f"redis: {m.get('published', 0)} hints sent, {m.get('delivered', 0)} tasks "
                      f"delivered, {m.get('fallback_polls', 0)} fallback polls")
            print(f"verdict={final['verdict']}")
            for p in workers.values():
                p.send_signal(signal.SIGTERM)
            codes = [p.wait(30) for p in workers.values()]
            print(f"remaining workers drained cleanly: {all(c == 0 for c in codes)}")
            return 0 if final["verdict"] == "PASS" and not any(codes) else 1
        finally:
            for p in [*workers.values(), server]:
                p.terminate()
            for p in [*workers.values(), server]:
                p.wait(30)


if __name__ == "__main__":
    sys.exit(main())

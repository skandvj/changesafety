"""Run the coordinator and two workers against a throwaway database.

Usage: python examples/coordinator_demo.py
"""

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from changesafety.storage.devdb import dev_cluster

SOURCE = Path(__file__).parent / "synthetic_python_repo"
CLI = [sys.executable, "-m", "changesafety.cli.main"]


def git(repo, *args):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    cmd = ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", *args]
    return subprocess.run(cmd, cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()


def call(port, token, path, body=None, **headers):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    with tempfile.TemporaryDirectory() as tmp, dev_cluster() as dsn:
        tmp = Path(tmp)
        repo, approval = tmp / "repo", tmp / "approval.yaml"
        shutil.copytree(SOURCE, repo)
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        with (repo / "src/greenhouse/units.py").open("a") as f:
            f.write("\n# edited\n")
        git(repo, "commit", "-qam", "edit")
        head = git(repo, "rev-parse", "HEAD")
        approval.write_text(subprocess.check_output(
            [*CLI, "approval-template", "--repo", repo, "--base", "HEAD~1", "--head", "HEAD"], text=True))

        token = secrets.token_hex(16)
        env = {**os.environ, "CHANGESAFETY_DSN": dsn, "CHANGESAFETY_API_TOKEN": token}
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        subprocess.run([*CLI, "migrate"], env=env, check=True)
        common = ["--repo", repo, "--approval", approval, "--state-dir", tmp / "state"]
        procs = [subprocess.Popen([*CLI, "serve", *common, "--port", str(port)], env=env)]
        procs += [subprocess.Popen([*CLI, "worker", *common], env=env) for _ in range(2)]
        try:
            deadline = time.monotonic() + 60
            while True:
                try:
                    call(port, token, "/healthz")
                    break
                except urllib.error.URLError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.1)
            plan = call(port, token, "/v1/plans", {"base": "HEAD~1", "head": "HEAD"})
            body = {"plan_id": plan["plan_id"], "trust_head": head}
            run = call(port, token, "/v1/runs", body, **{"Idempotency-Key": "demo"})["run_id"]
            again = call(port, token, "/v1/runs", body, **{"Idempotency-Key": "demo"})["run_id"]
            print(f"submitted {run}; resubmission returned same run: {run == again}")
            while (doc := call(port, token, f"/v1/runs/{run}"))["run_state"] == "RUNNING":
                if time.monotonic() > deadline:
                    sys.exit("timed out")
                time.sleep(0.2)
            for a in doc["attempts"]:
                print(f"  {a['worker_id']}  {a['outcome']:<8} {a['task_id']}")
            print(f"verdict={doc['verdict']}")
            return 0 if doc["verdict"] == "PASS" else 1
        finally:
            for p in procs:
                p.terminate()
            for p in procs:
                p.wait(30)


if __name__ == "__main__":
    sys.exit(main())

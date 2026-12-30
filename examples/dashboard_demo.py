"""Start a coordinator, run one change, and open the dashboard on it.

Usage: python examples/dashboard_demo.py

Needs `npm install && npm run build` in dashboard/ first. Press Ctrl-C to stop.
The API token stays in the dashboard server and is never shown in the browser.
"""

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
from coordinator_demo import CLI, SOURCE, call, git

from changesafety.storage.devdb import dev_cluster

DASH = Path(__file__).parents[1] / "dashboard"


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    if not (DASH / ".next").exists():
        sys.exit("run `npm install && npm run build` in dashboard/ first")
    with tempfile.TemporaryDirectory() as tmp, dev_cluster() as dsn:
        tmp = Path(tmp)
        repo, approval = tmp / "repo", tmp / "approval.yaml"
        shutil.copytree(SOURCE, repo)
        git(repo, "init", "-q")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        with (repo / "src/greenhouse/lighting.py").open("a") as f:
            f.write("\n# edited\n")
        git(repo, "commit", "-qam", "edit")
        head = git(repo, "rev-parse", "HEAD")
        approval.write_text(
            subprocess.check_output(
                [*CLI, "approval-template", "--repo", repo, "--base", "HEAD~1", "--head", "HEAD"],
                text=True,
            )
        )

        token = secrets.token_hex(16)
        env = {**os.environ, "CHANGESAFETY_DSN": dsn, "CHANGESAFETY_API_TOKEN": token}
        port, web = free_port(), free_port()
        subprocess.run([*CLI, "migrate"], env=env, check=True, stdout=subprocess.DEVNULL)
        common = ["--repo", repo, "--approval", approval, "--state-dir", tmp / "state"]
        procs = [
            subprocess.Popen(
                [*CLI, "serve", *common, "--port", str(port)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        ]
        procs.append(
            subprocess.Popen(
                [*CLI, "worker", *common],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
        procs.append(
            subprocess.Popen(
                ["npx", "next", "start", "--hostname", "127.0.0.1", "--port", str(web)],
                cwd=DASH,
                env={
                    **os.environ,
                    "CHANGESAFETY_COORDINATOR": f"http://127.0.0.1:{port}",
                    "CHANGESAFETY_API_TOKEN": token,
                },
            )
        )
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
            run = call(
                port,
                token,
                "/v1/runs",
                {"plan_id": plan["plan_id"], "trust_head": head},
                **{"Idempotency-Key": "demo"},
            )["run_id"]
            while call(port, token, f"/v1/runs/{run}")["run_state"] == "RUNNING":
                time.sleep(0.2)
            print(f"dashboard: http://127.0.0.1:{web}/runs/{run}", flush=True)
            signal.pause()
        except KeyboardInterrupt:
            pass
        finally:
            for p in procs:
                p.terminate()
            for p in procs:
                p.wait(30)
    return 0


if __name__ == "__main__":
    sys.exit(main())

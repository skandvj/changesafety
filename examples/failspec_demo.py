"""Resilience verification of a synthetic greenhouse service. Needs Docker.

Usage: python examples/failspec_demo.py [--break cache|store]

This script approves its own synthetic fixture so the example is self-contained.
A real pipeline must load its approval policy from a protected location outside
the repository under test.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SOURCE = Path(__file__).parent / "resilience_repo"
ENV = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


def git(repo, *args):
    cmd = ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", *args]
    return subprocess.run(cmd, cwd=repo, env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def cli(*args):
    return subprocess.run([sys.executable, "-m", "changesafety.cli.main", *map(str, args)],
                          capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--break", dest="broken", choices=["cache", "store"], help="inject a regression")
    opts = ap.parse_args()
    if cli("failspec", "pull").returncode:
        sys.exit("Docker is not available; start Docker and try again")
    with tempfile.TemporaryDirectory() as tmp:
        repo, state, approval = Path(tmp) / "repo", Path(tmp) / "state", Path(tmp) / "approval.yaml"
        shutil.copytree(SOURCE, repo)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        src = repo / "src/greenhouse"
        (src / "service.py").write_text((src / "service.py").read_text() + "# edited\n")
        if opts.broken == "cache":  # stop falling back when the cache is down
            f = src / "moisture.py"
            f.write_text(f.read_text().replace("pass  # fall back to the store", "raise"))
        if opts.broken == "store":  # retry writes without deduplication
            f = src / "waterlog.py"
            f.write_text(f.read_text().replace('"EVAL", APPEND_ONCE, 0, key', '"RPUSH", "waterings", key'))
        print("running experiments in disposable containers...")
        git(repo, "commit", "-qam", "change")
        head = git(repo, "rev-parse", "HEAD")

        revs = ["--repo", repo, "--base", base, "--head", head]
        draft = cli("approval-template", *revs)
        if draft.returncode:
            sys.exit(draft.stderr)
        approval.write_text(draft.stdout)
        common = ["--state-dir", state, "--approval", approval, "--format", "json"]
        plan = cli("plan", *revs, *common)
        if plan.returncode:
            sys.exit(plan.stderr)
        run = cli("verify", "--repo", repo, "--local", "--plan", json.loads(plan.stdout)["plan_id"],
                  "--trust-head", head, *common)
        if not run.stdout:
            sys.exit(run.stderr)
        doc = json.loads(run.stdout)
    for t in doc["tasks"]:
        print(f"{t['outcome']:<12} {t['task_id']}: {t['reason']}")
        if t["executor"] == "failspec":
            for c in t["cases"]:
                print(f"    {c['outcome']:<7} {c['id'].split('::')[1]:<34} {c['detail']}")
    print(f"verdict={doc['verdict']}")
    return run.returncode


if __name__ == "__main__":
    sys.exit(main())

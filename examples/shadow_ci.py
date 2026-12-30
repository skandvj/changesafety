"""Shadow-mode verification of the synthetic polyglot fixture.

Usage: python examples/shadow_ci.py OUTPUT_DIR [--break | --scenario NAME] [--telemetry TARGET]

Scenarios: pass, fail, inconclusive (a test produces no evidence),
error (the test process crashes), invalid-policy (exit 4).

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

SOURCE = Path(__file__).parent / "polyglot_repo"
ENV = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}


def git(repo, *args):
    cmd = ["git", "-c", "user.name=CI", "-c", "user.email=ci@example.invalid", *args]
    return subprocess.run(cmd, cwd=repo, env=ENV, check=True, capture_output=True, text=True).stdout.strip()


def cli(*args):
    return subprocess.run([sys.executable, "-m", "changesafety.cli.main", *map(str, args)],
                          capture_output=True, text=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out", type=Path)
    ap.add_argument("--break", dest="broken", action="store_true", help="inject a regression")
    ap.add_argument("--scenario", default="pass",
                    choices=("pass", "fail", "inconclusive", "error", "invalid-policy"))
    ap.add_argument("--telemetry", default="off")
    opts = ap.parse_args()
    scenario = "fail" if opts.broken else opts.scenario
    opts.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        repo, state, approval = Path(tmp) / "repo", Path(tmp) / "state", Path(tmp) / "approval.yaml"
        shutil.copytree(SOURCE, repo)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "base")
        base = git(repo, "rev-parse", "HEAD")
        price = "4 * zones" if scenario == "fail" else "zones * 3"
        (repo / "src/ferry/fares.py").write_text(f"def fare(zones):\n    return {price}\n")
        crash = {"inconclusive": 0, "error": 7}.get(scenario)
        if crash is not None:
            (repo / "tests/test_fares.py").write_text(
                f"import os\n\ndef test_fare():\n    os._exit({crash})\n")
        git(repo, "commit", "-qam", "change")
        head = git(repo, "rev-parse", "HEAD")

        revs = ["--repo", repo, "--base", base, "--head", head]
        draft = cli("approval-template", *revs)
        if draft.returncode:
            sys.exit(draft.stderr)
        approval.write_text(draft.stdout)
        if scenario == "invalid-policy":
            approval.write_text(draft.stdout.replace("trust: attested", "trust: everyone"))
        common = ["--state-dir", state, "--approval", approval, "--format", "json"]
        plan = cli("plan", *revs, *common, "--telemetry", opts.telemetry)
        if plan.returncode:
            print(plan.stderr, end="", file=sys.stderr)
            return plan.returncode
        (opts.out / "plan.json").write_text(plan.stdout)
        run = cli("verify", "--repo", repo, "--local", "--plan", json.loads(plan.stdout)["plan_id"],
                  "--trust-head", head, *common, "--telemetry", opts.telemetry)
        if not run.stdout:
            sys.exit(run.stderr)
        doc = json.loads(run.stdout)
        shutil.copytree(state / "runs" / doc["run_id"], opts.out / "run", dirs_exist_ok=True)
        brief = cli("summary", doc["run_id"], "--repo", repo, "--state-dir", state, "--format", "json")
        (opts.out / "summary.json").write_text(brief.stdout)
    s = doc["shadow"]
    print(f"verdict={doc['verdict']} selected={s['selected_checks']}/{s['total_checks']} "
          f"missed_failures={len(s['missed_failures'])}")
    return run.returncode


if __name__ == "__main__":
    sys.exit(main())

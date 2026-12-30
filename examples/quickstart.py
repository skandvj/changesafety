"""Analyze, approve, plan, and verify one synthetic change in a single command.

Usage: python examples/quickstart.py [NEW_DIRECTORY]

Creates a throwaway Git repository in NEW_DIRECTORY (default: a temporary
directory), changes one file, and prints the verdict. The approval file is
written outside the repository, as a real setup should do.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
CLI = [sys.executable, "-m", "changesafety.cli.main"]


def run(*args, ok=(0,)):
    res = subprocess.run([*CLI, *map(str, args)], capture_output=True, text=True)
    if res.returncode not in ok:
        sys.exit(res.stderr or res.stdout)
    return res.stdout


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(tmp) / "demo"
        repo, approval, state = root / "repo", root / "approval.yaml", root / "state"
        subprocess.run([sys.executable, HERE / "make_demo_repo.py", repo], check=True)
        revs = ["--repo", repo, "--base", "HEAD~1", "--head", "HEAD"]
        print(run("analyze", *revs), end="", flush=True)
        approval.write_text(run("approval-template", *revs))
        print(f"\nApproval written to {approval}. Review it before real use.\n", flush=True)
        plan = run("plan", *revs, "--approval", approval, "--state-dir", state,
                   "--format", "json")  # fmt: skip
        plan_id = json.loads(plan)["plan_id"]
        head = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        code = subprocess.run([*CLI, "verify", "--repo", repo, "--local", "--plan", plan_id,
                               "--approval", approval, "--state-dir", state, "--trust-head", head],
                              text=True).returncode  # fmt: skip
        print(f"\nFiles are in {root}" if len(sys.argv) > 1 else "", flush=True)
        return code


if __name__ == "__main__":
    sys.exit(main())

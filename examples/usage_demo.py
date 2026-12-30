"""Show experimental usage recording on a small synthetic repository.

Usage: python examples/usage_demo.py

The first run records which files each test file uses. The second run breaks
one module and reports which test files the earlier recording would have
selected. The full suite still runs.

This script approves its own synthetic fixture. A real setup keeps its
approval file outside the repository and reviews it first.
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

CLI = [sys.executable, "-m", "changesafety.cli.main"]
ENV = {
    "PATH": os.environ["PATH"],
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}

FILES = {
    "changesafety.yaml": """\
version: 1
python_roots: [src]
components:
  bakery:
    paths: [src/**]
    checks: [bread]
checks:
  bread:
    executor: pytest
    args: [tests/test_bread.py]
    inputs: [tests/test_bread.py]
    timeout_seconds: 60
    required: true
full_suite:
  executor: pytest
  args: [tests]
  inputs: [tests/**, src/**]
  timeout_seconds: 120
""",
    "src/bakery/__init__.py": "",
    "src/bakery/bread.py": "def loaves(flour_kg):\n    return flour_kg * 2\n",
    "src/bakery/cake.py": "def slices(layers):\n    return layers * 8\n",
    "src/bakery/menu.py": (
        "from bakery import bread, cake\n\n\n"
        "def cake_slices(layers):\n    return cake.slices(layers)\n\n\n"
        "def bread_loaves(flour_kg):\n    return bread.loaves(flour_kg)\n"
    ),
    "src/bakery/prices.json": '{"bread": 4, "cake": 3}\n',
    "tests/test_bread.py": (
        "from bakery.bread import loaves\n\n\n"
        "def test_loaves():\n    assert loaves(3) == 6\n"
    ),
    "tests/test_menu.py": (
        "from bakery.menu import cake_slices\n\n\n"
        "def test_cake_from_menu():\n    assert cake_slices(2) == 16\n"
    ),
    "tests/test_prices.py": (
        "import json\nfrom pathlib import Path\n\n\n"
        "def test_prices():\n"
        "    assert json.loads(Path('src/bakery/prices.json').read_text())['bread'] > 0\n"
    ),
}


def git(repo, *args):
    ident = ["-c", "user.name=Demo", "-c", "user.email=demo@example.invalid"]
    cmd = ["git", *ident, *args]
    return subprocess.run(cmd, cwd=repo, env=ENV, check=True, capture_output=True,
                          text=True).stdout.strip()  # fmt: skip


def cli(*args, ok=(0,)):
    res = subprocess.run([*CLI, *map(str, args)], capture_output=True, text=True)
    if res.returncode not in ok:
        sys.exit(res.stderr or res.stdout)
    return res.stdout


def main():
    if len(sys.argv) != 1:
        sys.exit(__doc__)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo, approval = root / "repo", root / "approval.yaml"
        for name, text in FILES.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text(text)
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "base")
        base = git(repo, "rev-parse", "HEAD")

        draft = cli("approval-template", "--repo", repo, "--base", base, "--head", base)
        approval.write_text(draft + "no_checks: {allow_no_diff: true}\n")
        common = ["--repo", repo, "--approval", approval, "--state-dir", root / "state"]

        def verify(head, ok):
            plan = cli("plan", *common, "--base", base, "--head", head, "--format", "json")
            return cli("verify", *common, "--local", "--plan", json.loads(plan)["plan_id"],
                       "--trust-head", head, "--record-usage", ok=ok)  # fmt: skip

        print("== First run: record usage\n")
        print(verify(base, (0,)))

        (repo / "src/bakery/cake.py").write_text("def slices(layers):\n    return layers * 6\n")
        git(repo, "commit", "-q", "-am", "break cake")
        print("== Second run: break src/bakery/cake.py\n")
        out = verify(git(repo, "rev-parse", "HEAD"), (1,))
        print(out, end="")
        expected = ["Would select 1 of 3 test files", "tests/test_menu.py: recorded",
                    "would have missed: 0"]  # fmt: skip
        if missing := [e for e in expected if e not in out]:
            sys.exit(f"unexpected output, missing: {missing}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Install ChangeSafety in a fresh directory and time the first result.

Usage: python scripts/clean_room.py [--from DIR]

Copies the project (without .git, virtualenvs, or build output) into a new
temporary directory, creates a virtual environment, installs from the lock
file, and runs the quickstart. Prints each step's duration. Needs network
access to download packages. Python, Git, and this script's interpreter are
prerequisites and are not installed here.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parents[1]
SKIP = shutil.ignore_patterns(".git", ".venv", "node_modules", ".next", "__pycache__", "dist",
                              "build", "*.egg-info", ".pytest_cache", ".mypy_cache",
                              ".ruff_cache", ".hypothesis", "private-archive")  # fmt: skip


def step(name, cmd, cwd, env, log):
    t = time.monotonic()
    res = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    took = time.monotonic() - t
    log.append(f"{name:<22} {took:6.1f} s")
    print(log[-1], flush=True)
    if res.returncode not in (0,) and name != "quickstart":
        sys.exit(res.stdout + res.stderr)
    return res


def main():
    src = Path(sys.argv[2]).resolve() if sys.argv[1:2] == ["--from"] else ROOT
    log: list[str] = []
    with tempfile.TemporaryDirectory(prefix="cs-clean-") as tmp:
        proj, venv = Path(tmp) / "changesafety", Path(tmp) / "venv"
        shutil.copytree(src, proj, ignore=SKIP)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CHANGESAFETY_", "PYTHON"))}
        py = venv / "bin" / "python"
        total = time.monotonic()
        step("create venv", [sys.executable, "-m", "venv", venv], proj, env, log)
        step("upgrade pip", [py, "-m", "pip", "install", "-q", "--upgrade", "pip"], proj, env, log)
        step("install lock file", [py, "-m", "pip", "install", "-q", "-r",
                                   "requirements-dev.lock"], proj, env, log)  # fmt: skip
        step("install package", [py, "-m", "pip", "install", "-q", "--no-build-isolation",
                                 "--no-deps", "."], proj, env, log)  # fmt: skip
        res = step("quickstart", [py, "examples/quickstart.py"], proj, env, log)
        verdict = [line for line in res.stdout.splitlines() if line.startswith("Verdict:")]
        print(f"{'total':<22} {time.monotonic() - total:6.1f} s")
        print(f"quickstart exit code {res.returncode}; {verdict[-1] if verdict else 'no verdict'}")
        return 0 if res.returncode == 0 and verdict == ["Verdict: PASS"] else 1


if __name__ == "__main__":
    sys.exit(main())

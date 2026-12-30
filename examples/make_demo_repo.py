"""Create a throwaway Git repository from the greenhouse fixture.

Usage: python examples/make_demo_repo.py NEW_DIRECTORY
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).parent / "synthetic_python_repo"
ENV = {
    "PATH": os.environ["PATH"],
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
}


def git(repo: Path, *args: str) -> None:
    ident = ["-c", "user.name=Demo", "-c", "user.email=demo@example.invalid"]
    subprocess.run(["git", *ident, *args], cwd=repo, env=ENV, check=True)


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    repo = Path(sys.argv[1])
    shutil.copytree(SOURCE, repo)  # fails if the directory already exists
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    with (repo / "src/greenhouse/soil.py").open("a") as f:
        f.write("\nDRY_LIMIT = 20\n")
    git(repo, "commit", "-q", "-am", "edit soil")
    print(f"changesafety analyze --repo {repo} --base HEAD~1 --head HEAD")


if __name__ == "__main__":
    main()

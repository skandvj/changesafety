"""A throwaway local PostgreSQL cluster reachable only through a Unix socket."""

import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from changesafety.errors import ToolError


def _bin(name: str) -> str:
    exe = shutil.which(name)
    if exe is None:
        raise ToolError(f"{name} not found; install PostgreSQL or set CHANGESAFETY_DSN")
    return exe


@contextmanager
def dev_cluster() -> Iterator[str]:
    # Unix socket paths are length-limited, so use a short directory.
    with tempfile.TemporaryDirectory(prefix="cspg-", dir="/tmp") as tmp:
        data = str(Path(tmp) / "data")
        subprocess.run([_bin("initdb"), "-D", data, "-U", "cs", "-A", "trust", "-E", "UTF8",
                        "--no-locale", "--no-sync"], check=True, capture_output=True)  # fmt: skip
        opts = f"-c listen_addresses='' -k {tmp} -c fsync=off"
        subprocess.run([_bin("pg_ctl"), "-D", data, "-o", opts, "-l", f"{tmp}/log", "-w", "start"],
                       check=True, capture_output=True)  # fmt: skip
        try:
            yield f"host={tmp} user=cs dbname=postgres"
        finally:
            subprocess.run([_bin("pg_ctl"), "-D", data, "-m", "immediate", "-w", "stop"],
                           capture_output=True)  # fmt: skip

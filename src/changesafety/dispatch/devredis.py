"""A throwaway local Redis reachable only through a Unix socket."""

import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from changesafety.errors import ToolError


class DevRedis:
    def __init__(self, folder: str) -> None:
        exe = shutil.which("redis-server")
        if exe is None:
            raise ToolError("redis-server not found; install Redis")
        self.exe, self.sock = exe, str(Path(folder) / "r.sock")
        self.url = f"unix://{self.sock}"
        self.proc: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        Path(self.sock).unlink(missing_ok=True)
        self.proc = subprocess.Popen(
            [self.exe, "--port", "0", "--unixsocket", self.sock, "--save", "",
             "--appendonly", "no"], stdout=subprocess.DEVNULL)  # fmt: skip
        for _ in range(200):
            if Path(self.sock).exists():
                return
            time.sleep(0.02)
        self.stop()
        raise ToolError("redis-server did not start")

    def stop(self) -> None:
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc = None


@contextmanager
def dev_redis() -> Iterator[DevRedis]:
    with tempfile.TemporaryDirectory(prefix="csr-", dir="/tmp") as tmp:
        r = DevRedis(tmp)
        r.start()
        try:
            yield r
        finally:
            r.stop()

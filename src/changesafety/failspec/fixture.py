"""Disposable Docker fixtures. Only this module talks to Docker.

The application and its dependencies share an internal network with no route
out. Toxiproxy alone also joins a bridge network, and its ports are published
on 127.0.0.1. No host paths or sockets are mounted anywhere.
"""

import contextlib
import http.client
import io
import json
import os
import shutil
import subprocess
import tarfile
import time
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from changesafety.errors import ToolError
from changesafety.failspec.contract import FIXTURES, Fault, scalar
from changesafety.failspec.toxiproxy import Toxiproxy, http_json

TOXIPROXY_IMAGE = (
    "ghcr.io/shopify/toxiproxy:2.12.0"
    "@sha256:9378ed52a28bc50edc1350f936f518f31fa95f0d15917d6eb40b8e376d1a214e"
)
PYTHON_IMAGE = (
    "python:3.13-alpine@sha256:2dafa4c95926379dcc636436837cce19e084c7c42cf65f141e011529febca06e"
)
REDIS_IMAGE = (
    "redis:7-alpine@sha256:6ab0b6e7381779332f97b8ca76193e45b0756f38d4c0dcda72dbb3c32061ab99"
)
IMAGES = (TOXIPROXY_IMAGE, PYTHON_IMAGE, REDIS_IMAGE)
LABEL = "changesafety.fixture"
SEED_MOISTURE = 42
MAX_APP_BYTES = 20_000_000

_BOOT = (
    "import sys, tarfile, runpy, os\n"
    "tarfile.open(fileobj=sys.stdin.buffer, mode='r|').extractall('/app', filter='data')\n"
    "sys.path.insert(0, '/app/src'); os.chdir('/app')\n"
    f"runpy.run_path({FIXTURES['greenhouse-service'].entrypoint!r}, run_name='__main__')\n"
)
_LIMITS = ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
           "--memory", "128m", "--cpus", "1", "--pids-limit", "64", "--user", "65534:65534",
           "--pull", "never", "--log-opt", "max-size=1m"]  # fmt: skip


class Fixture(Protocol):
    id: str

    def start(self) -> None: ...
    def request(self, route: str, key: str, timeout: float) -> tuple[int, dict[str, str]]: ...
    def inject(self, fault: Fault) -> None: ...
    def active(self, fault: Fault) -> bool: ...
    def clear(self) -> None: ...
    def records(self) -> Counter[str]: ...
    def destroy(self) -> None: ...


def docker(*args: str, timeout: float = 30, check: bool = True) -> str:
    exe = shutil.which("docker")
    if exe is None:
        raise ToolError("docker is not installed")
    try:
        res = subprocess.run([exe, *args], capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)  # fmt: skip
    except subprocess.TimeoutExpired:
        raise ToolError(f"docker {args[0]} timed out") from None
    if check and res.returncode:
        raise ToolError(f"docker {args[0]} failed: {res.stderr.strip()[:300]}")
    return res.stdout


def docker_ready() -> bool:
    try:
        docker("image", "inspect", "--format", "{{.Id}}", *IMAGES, timeout=10)
    except ToolError:
        return False
    return True


def pull_images() -> None:
    for image in IMAGES:
        docker("pull", "-q", image, timeout=600)


def leftovers(fid: str | None = None) -> list[str]:
    flt = f"label={LABEL}={fid}" if fid else f"label={LABEL}"
    return [*docker("ps", "-aq", "--filter", flt).split(),
            *docker("network", "ls", "-q", "--filter", flt).split()]  # fmt: skip


def remove(fid: str) -> None:
    flt = f"label={LABEL}={fid}"
    if ids := docker("ps", "-aq", "--filter", flt).split():
        docker("rm", "-f", "-v", *ids)
    if nets := docker("network", "ls", "-q", "--filter", flt).split():
        docker("network", "rm", *nets)
    if leftovers(fid):
        raise ToolError(f"resources of fixture {fid} remain")


def _pack(workdir: Path) -> bytes:
    buf, total = io.BytesIO(), 0
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for p in sorted((workdir / "src").rglob("*")):
            if p.is_file() and not p.is_symlink():
                data = p.read_bytes()
                total += len(data)
                if total > MAX_APP_BYTES:
                    raise ToolError("application source is too large for the fixture")
                info = tarfile.TarInfo(p.relative_to(workdir).as_posix())
                info.size, info.mode = len(data), 0o644
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class DockerFixture:
    deps = FIXTURES["greenhouse-service"].dependencies

    def __init__(self, workdir: Path) -> None:
        self.id = f"csfx-{uuid.uuid4().hex[:12]}"
        self.workdir = workdir
        self.app: subprocess.Popen[bytes] | None = None

    def _run(self, name: str, net: str, *args: str) -> None:
        docker(
            "run",
            "-d",
            "--name",
            f"{self.id}-{name}",
            "--label",
            f"{LABEL}={self.id}",
            "--network",
            f"{self.id}-{net}",
            "--network-alias",
            name,
            *_LIMITS,
            *args,
        )

    def _cli(self, dep: str, *cmd: str) -> str:
        return docker("exec", f"{self.id}-{dep}", "redis-cli", *cmd, timeout=10).strip()

    def _port(self, inner: int) -> int:
        return int(docker("port", f"{self.id}-proxy", f"{inner}/tcp").split()[0].rpartition(":")[2])

    def start(self) -> None:
        source = _pack(self.workdir)
        lab = ["--label", f"{LABEL}={self.id}"]
        docker("network", "create", "--internal", *lab, f"{self.id}-in")
        docker("network", "create", *lab, f"{self.id}-out")
        for dep in self.deps:
            self._run(dep, "in", REDIS_IMAGE, "redis-server", "--save", "", "--appendonly", "no")
        self._run("proxy", "out", "-p", "127.0.0.1::8474", "-p", "127.0.0.1::8080",
                  TOXIPROXY_IMAGE)  # fmt: skip
        docker("network", "connect", "--alias", "proxy", f"{self.id}-in", f"{self.id}-proxy")
        self.proxy = Toxiproxy(self._port(8474), self.deps)
        self.front = self._port(8080)
        _until(lambda: self.proxy.call("GET", "/version"), "toxiproxy")
        _until(lambda: self._cli("store", "SET", "moisture", str(SEED_MOISTURE)) == "OK", "store")
        _until(lambda: self._cli("cache", "PING") == "PONG", "cache")
        env = []
        for i, dep in enumerate(self.deps):
            self.proxy.create(dep, 20000 + i, f"{dep}:6379")
            env += ["-e", f"{dep.upper()}_ADDR=proxy:{20000 + i}"]
        self.proxy.create("front", 8080, "app:8000")
        self.app = subprocess.Popen(
            ["docker", "run", "-i", "--name", f"{self.id}-app", *lab,
             "--network", f"{self.id}-in", "--network-alias", "app", *_LIMITS,
             "--tmpfs", "/app:size=32m,mode=1777", *env, PYTHON_IMAGE,
             "python", "-I", "-B", "-u", "-c", _BOOT],
            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True)  # fmt: skip
        assert self.app.stdin
        with contextlib.suppress(BrokenPipeError), self.app.stdin:
            self.app.stdin.write(source)
        # A dead application is judged by the baseline, so don't fail setup here.
        end = time.monotonic() + 15
        while time.monotonic() < end and self.app.poll() is None:
            with contextlib.suppress(OSError, http.client.HTTPException):
                if http_json(self.front, "GET", "/health", timeout=1)[0] == 200:
                    return
            time.sleep(0.1)

    def request(self, route: str, key: str, timeout: float) -> tuple[int, dict[str, str]]:
        fields = FIXTURES["greenhouse-service"].routes[route]
        if route == "read-moisture":
            status, body = http_json(self.front, "GET", "/moisture", timeout=timeout)
        else:
            status, body = http_json(self.front, "POST", "/waterings", {"key": key}, timeout)
        body = body if isinstance(body, dict) else {}
        return status, {k: scalar(body[k])[:100] for k in fields if k in body}

    def inject(self, fault: Fault) -> None:
        self.proxy.inject(fault)

    def active(self, fault: Fault) -> bool:
        return self.proxy.active(fault)

    def clear(self) -> None:
        self.proxy.clear()

    def records(self) -> Counter[str]:
        """Read the store directly, bypassing both the proxy and the application."""
        out = docker("exec", f"{self.id}-store", "redis-cli", "--json", "LRANGE", "waterings",
                     "0", "-1", timeout=10)  # fmt: skip
        try:
            return Counter(str(k) for k in json.loads(out))
        except (ValueError, TypeError):
            raise ToolError("cannot read records from the store") from None

    def destroy(self) -> None:
        remove(self.id)
        if self.app:
            self.app.kill()
            self.app.wait(10)


def _until(fn: Callable[[], object], what: str) -> None:
    end = time.monotonic() + 15
    while True:
        try:
            if fn():
                return
        except ToolError:
            if time.monotonic() > end:
                raise
        if time.monotonic() > end:
            raise ToolError(f"{what} did not become ready")
        time.sleep(0.1)


# -- quarantine -------------------------------------------------------------


class Quarantine:
    """Markers for fixtures whose cleanup failed. Any marker blocks new experiments."""

    def __init__(self, folder: Path | None = None) -> None:
        base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
        self.folder = folder or Path(base) / "changesafety" / "quarantine"

    def entries(self) -> list[str]:
        return sorted(p.name for p in self.folder.glob("csfx-*")) if self.folder.is_dir() else []

    def add(self, fid: str, why: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / fid).write_text(why)

    def release(self) -> list[str]:
        done = self.entries()
        for fid in done:
            remove(fid)
            (self.folder / fid).unlink()
        return done

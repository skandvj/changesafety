"""Write-once artifact files on the coordinator, outside any transaction."""

import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from changesafety.errors import InputError
from changesafety.remote.protocol import (
    ARTIFACT_NAME,
    DIGEST,
    MAX_ARTIFACT,
    MAX_ARTIFACTS,
    MAX_ATTEMPT_BYTES,
)
from changesafety.storage.postgres import Conflict, Lease

_RUN = re.compile(r"run-[0-9a-f]{32}")


def attempt_rel(lease: Lease) -> str:
    return f"tasks/{lease.position:04d}/{lease.attempt}"


def check_ref(name: str, digest: str, size: int) -> None:
    if not ARTIFACT_NAME.fullmatch(name) or not DIGEST.fullmatch(digest):
        raise InputError("malformed artifact reference")
    if not 0 <= size <= MAX_ARTIFACT:
        raise InputError("artifact exceeds the size limit")


class ArtifactStore:
    def __init__(self, state_dir: Path) -> None:
        self.root = state_dir / "runs"
        self.incoming = state_dir / "incoming"
        self._lock = threading.Lock()  # quota checks within one coordinator

    def run_dir(self, run: str) -> Path:
        if not _RUN.fullmatch(run):
            raise InputError("malformed run id")
        return self.root / run

    def put(self, lease: Lease, name: str, digest: str, size: int,
            data: Iterable[bytes]) -> None:  # fmt: skip
        check_ref(name, digest, size)
        folder = self.run_dir(lease.run_id) / attempt_rel(lease)
        self.incoming.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.incoming)
        try:
            h, got = hashlib.sha256(), 0
            with os.fdopen(fd, "wb") as f:
                for part in data:
                    got += len(part)
                    if got > size:
                        raise InputError("artifact is larger than declared")
                    h.update(part)
                    f.write(part)
            if got != size or "sha256:" + h.hexdigest() != digest:
                raise InputError("artifact does not match its declared size and digest")
            with self._lock:
                target = folder / name
                if target.exists():
                    if "sha256:" + hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                        raise Conflict("a different artifact with this name already exists")
                    return
                folder.mkdir(parents=True, exist_ok=True)
                sizes = [p.stat().st_size for p in folder.iterdir()]
                if len(sizes) >= MAX_ARTIFACTS or sum(sizes) + size > MAX_ATTEMPT_BYTES:
                    raise InputError("attempt exceeds its artifact quota")
                os.link(tmp, target)  # fails rather than overwrite
        finally:
            Path(tmp).unlink(missing_ok=True)

    def sweep(self, referenced: Callable[[str, int, int], bool | None],
              grace: float = 3600) -> int:  # fmt: skip
        """Delete old artifacts of finished attempts that back no evidence.

        Directories this database doesn't know are left alone.
        """
        cutoff, removed = time.time() - grace, 0
        if self.incoming.is_dir():
            for p in self.incoming.iterdir():
                if p.stat().st_mtime <= cutoff:
                    p.unlink(missing_ok=True)
                    removed += 1
        for d in self.root.glob("run-*/tasks/*/*"):
            run = d.parents[2].name
            if not (d.is_dir() and d.name.isdigit() and d.parent.name.isdigit()):
                continue
            if d.stat().st_mtime > cutoff:
                continue
            if referenced(run, int(d.parent.name), int(d.name)) is False:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        return removed

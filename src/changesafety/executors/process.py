"""Bounded subprocess execution with process-group cleanup (POSIX)."""

import contextlib
import os
import signal
import subprocess
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

MAX_OUTPUT_BYTES = 5_000_000


@dataclass(frozen=True)
class ProcessResult:
    exit_code: int | None
    timed_out: bool
    output_truncated: bool
    canceled: bool = False


# A context variable lets a caller cancel without widening the executor interface.
_CANCEL: ContextVar[threading.Event | None] = ContextVar("cancel", default=None)


@contextlib.contextmanager
def cancel_on(event: threading.Event) -> Iterator[None]:
    token = _CANCEL.set(event)
    try:
        yield
    finally:
        _CANCEL.reset(token)


def cancel_event() -> threading.Event:
    """The current cancellation signal, or one that never fires."""
    return _CANCEL.get() or threading.Event()


def _kill_group(pgid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, sig)


def run_bounded(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str], timeout: float, log: Path,
    grace: float = 2.0,
) -> ProcessResult:  # fmt: skip
    """Run argv in its own session. Output goes to a file, so a full pipe cannot
    deadlock. Every remaining member of the process group is killed afterwards."""
    timed_out = canceled = False
    cancel = _CANCEL.get()
    with log.open("wb") as sink:
        proc = subprocess.Popen(
            list(argv), cwd=cwd, env=dict(env), stdin=subprocess.DEVNULL, stdout=sink,
            stderr=subprocess.STDOUT, start_new_session=True, shell=False,
        )  # fmt: skip
        try:
            deadline = time.monotonic() + timeout
            while proc.poll() is None:
                if cancel is not None and cancel.is_set():
                    canceled = True
                    break
                if time.monotonic() > deadline:
                    timed_out = True
                    break
                if log.stat().st_size > MAX_OUTPUT_BYTES * 4:
                    break  # runaway output; killed below
                time.sleep(0.02)
            if proc.poll() is None:
                _kill_group(proc.pid, signal.SIGTERM)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(grace)
        finally:
            _kill_group(proc.pid, signal.SIGKILL)
            proc.wait()
    truncated = log.stat().st_size > MAX_OUTPUT_BYTES
    if truncated:
        with log.open("r+b") as f:
            f.truncate(MAX_OUTPUT_BYTES)
    stopped = timed_out or canceled
    return ProcessResult(None if stopped else proc.returncode, timed_out, truncated, canceled)

"""Hold an acquire request open until work appears, without a broker."""

import threading
import time
from typing import Protocol

from changesafety.storage.postgres import Lease, PgStore


class Dispatch(Protocol):
    def acquire(self, worker: str, request_id: str,
                wait: float) -> tuple[Lease | None, bool]: ...  # fmt: skip
    def ack(self, lease: Lease) -> None: ...
    def start(self) -> object: ...
    def halt(self) -> None: ...
    def stop(self) -> None: ...


class LocalDispatch:
    def __init__(self, store: PgStore, recheck: float = 2.0, max_waiting: int = 48) -> None:
        # `recheck` bounds the delay for work created by another process.
        self.store, self.recheck = store, recheck
        self._slots = threading.BoundedSemaphore(max_waiting)
        self._halted = False

    def acquire(self, worker: str, request_id: str,
                wait: float) -> tuple[Lease | None, bool]:  # fmt: skip
        end = time.monotonic() + wait
        seen = self.store.generation  # read before claiming so no wake-up is missed
        got = self.store.claim_for(worker, request_id)
        if got[0] or got[1] or wait <= 0 or not self._slots.acquire(blocking=False):
            return got
        try:
            while not self._halted and (left := end - time.monotonic()) > 0:
                self.store.wait_for_change(seen, min(left, self.recheck))
                seen = self.store.generation
                got = self.store.claim_for(worker, request_id)
                if got[0] or got[1]:
                    break
            return got
        finally:
            self._slots.release()

    def ack(self, lease: Lease) -> None:
        pass

    def start(self) -> "LocalDispatch":
        return self

    def halt(self) -> None:
        self._halted = True
        self.store.wake()

    def stop(self) -> None:
        self.halt()

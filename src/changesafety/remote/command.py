"""The `remote-worker` command. Needs no database driver, repository, or approval file."""

import argparse
import logging
import os
import signal

from changesafety.errors import InputError
from changesafety.executors.registry import runnable_executors
from changesafety.remote.worker import RemoteWorker


def run(args: argparse.Namespace) -> int:
    token = os.environ.pop("CHANGESAFETY_WORKER_TOKEN", "")
    if not token:
        raise InputError("set the CHANGESAFETY_WORKER_TOKEN environment variable")
    logging.basicConfig(level=logging.INFO)
    w = RemoteWorker(args.coordinator, token, runnable_executors(), name=args.name,
                     concurrency=args.concurrency, drain_grace=args.drain_seconds,
                     ca=args.ca.read_bytes() if args.ca else None)  # fmt: skip

    def on_signal(*_: object) -> None:
        # First signal drains; a second hands unfinished work back.
        if w.draining.is_set():
            w.hurry = True
        w.draining.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, on_signal)
    try:
        w.register()
        logging.getLogger("changesafety").info(
            "registered as %s", w.id, extra={"fields": {"event": "registered", "worker_id": w.id}}
        )
        w.serve()
    finally:
        w.close()
    return 0

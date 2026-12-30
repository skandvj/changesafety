"""Implementations of the coordinator CLI commands. Secrets come from the environment."""

import argparse
import logging
import os
import signal
import threading

from changesafety import telemetry as tel
from changesafety.coordinator.service import Config, Coordinator, Worker
from changesafety.errors import InputError
from changesafety.executors.registry import all_executors, rechecks
from changesafety.storage.local import default_state_dir
from changesafety.storage.postgres import PgStore, Settings, migrate


def _env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise InputError(f"set the {name} environment variable")
    return value


def run(args: argparse.Namespace) -> int:
    dsn = _env("CHANGESAFETY_DSN")
    if args.command == "migrate":
        applied = migrate(dsn)
        print(f"applied: {', '.join(applied) or 'nothing (up to date)'}")
        return 0
    logging.basicConfig(level=logging.INFO)
    settings = Settings(args.lease_seconds, args.max_attempts)
    cfg = Config(args.repo.resolve(), args.approval.resolve(),
                 (args.state_dir or default_state_dir()).resolve())  # fmt: skip
    cfg.load()
    size = args.db_pool or (10 if args.command == "serve" else 4)
    store = PgStore(dsn, settings, pool_size=size)
    try:
        return _serve(args, Coordinator(cfg, store, all_executors()))
    finally:
        store.close()


def _sample(store: PgStore, stop: threading.Event, every: float = 10.0) -> None:
    import psycopg

    while True:
        try:
            g = store.gauges()
            tel.record("tasks", g["ready"], state="READY")
            tel.record("tasks", g["retry_wait"], state="RETRY_WAIT")
            tel.record("tasks", g["leased"], state="LEASED")
            tel.record("oldest_ready.age", g["oldest"])
            tel.record("worker.capacity", g["capacity"])
            tel.record("outbox.backlog", g["backlog"])
        except psycopg.Error as exc:
            tel.log.warning("cannot sample queue metrics: %s", exc)
        if stop.wait(every):
            return


def _serve(args: argparse.Namespace, coord: Coordinator) -> int:
    if args.command == "serve":
        import uvicorn

        from changesafety.coordinator.api import create_app

        api_token = _env("CHANGESAFETY_API_TOKEN")
        app = create_app(coord, api_token)
        server = None
        if args.redis and not args.grpc:
            raise InputError("--redis requires --grpc")
        if args.grpc:
            from changesafety.remote.server import RemoteServer, WorkerService

            enroll = _env("CHANGESAFETY_WORKER_TOKEN")
            if enroll == api_token:
                raise InputError("the worker token must differ from the API token")
            if bool(args.tls_cert) != bool(args.tls_key):
                raise InputError("--tls-cert and --tls-key go together")
            tls = (args.tls_key.read_bytes(), args.tls_cert.read_bytes()) if args.tls_key else None
            from changesafety.dispatch.local import Dispatch, LocalDispatch

            dispatch: Dispatch | None = None if args.no_wait else LocalDispatch(coord.store)
            if args.redis:
                from changesafety.dispatch.streams import StreamDispatch

                streams = StreamDispatch(coord.store, _env("CHANGESAFETY_REDIS_URL"))
                app, dispatch = create_app(coord, api_token, streams.status), streams
            service = WorkerService(coord, enroll, rechecks=rechecks(),
                                    dispatch=dispatch)  # fmt: skip
            server = RemoteServer(service, args.grpc, tls=tls).start()
        halt = threading.Event()
        sampler = threading.Thread(target=_sample, args=(coord.store, halt), daemon=True)
        if tel.enabled():
            sampler.start()
        # uvicorn re-raises SIGTERM after shutting down. Absorb it so cleanup runs.
        previous = signal.signal(signal.SIGTERM, lambda *_: None)
        try:
            uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
        finally:
            signal.signal(signal.SIGTERM, previous)
            halt.set()
            if sampler.is_alive():
                sampler.join(6)
            if server:
                server.stop()
        return 0
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())  # finish the current task, then exit
    Worker(coord).run_forever(stop)
    return 0

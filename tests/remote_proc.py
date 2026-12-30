"""Child processes for remote worker crash tests. Failpoints exist only here."""

import os
import sys
import time
from pathlib import Path


def main():
    role, point, marker, *args = sys.argv[1:]

    def fp(name):
        if name != point or Path(marker).exists():
            return
        Path(marker).write_text(name)
        if role == "server":
            os._exit(17)
        time.sleep(600)  # hold the worker here until the test kills it

    if role == "server":
        from changesafety.coordinator.service import Config, Coordinator
        from changesafety.executors.pytest_executor import default_executors, recheck
        from changesafety.remote.server import RemoteServer, WorkerService
        from changesafety.storage.postgres import PgStore, Settings

        dsn, repo, approval, state, addr, token = args
        store = PgStore(dsn, Settings(lease_seconds=6, backoff_seconds=0))
        coord = Coordinator(Config(Path(repo), Path(approval), Path(state)), store,
                            default_executors())  # fmt: skip
        svc = WorkerService(coord, token, poll=0.1, rechecks={"pytest": recheck}, failpoint=fp)
        RemoteServer(svc, addr, reap_every=0.2).start()
        print("ready", flush=True)
        time.sleep(600)
    else:
        from changesafety.executors.pytest_executor import default_executors
        from changesafety.remote.worker import RemoteWorker

        addr, token = args
        RemoteWorker(addr, token, default_executors(), failpoint=fp).serve()


if __name__ == "__main__":
    main()


def publish_and_die(dsn, url, point):
    from changesafety.dispatch.streams import StreamDispatch
    from changesafety.storage.postgres import PgStore

    def fp(name):
        if name == point:
            os._exit(17)

    StreamDispatch(PgStore(dsn), url, failpoint=fp).publish()

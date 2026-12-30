"""A worker that talks to the coordinator only over gRPC."""

import logging
import random
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from changesafety import telemetry as tel
from changesafety.errors import ChangeSafetyError, InputError, ToolError
from changesafety.executors.contract import ExecutionResult, Outcome, TestExecutor
from changesafety.executors.process import cancel_on
from changesafety.executors.runner import execute_task, now
from changesafety.git.adapter import TreeEntry
from changesafety.remote.protocol import (
    ARTIFACT_NAME,
    MAX_BUNDLE,
    MAX_MESSAGE,
    OPTIONS,
    RETRYABLE,
    chunks,
    grpc,
    pb,
    require_tls_off_host,
    rpc,
    sha256,
    unpack_source,
)

log = logging.getLogger("changesafety")
type Source = tuple[dict[str, TreeEntry], dict[str, bytes]]


class Unavailable(ToolError):
    """Retries ran out. The call may or may not have taken effect."""


class Rejected(ChangeSafetyError):
    def __init__(self, code: Any, message: str) -> None:
        super().__init__(f"{code.name}: {message}")
        self.code = code


def capabilities(executors: Mapping[str, TestExecutor]) -> list[str]:
    return [
        *(f"executor:{e.name}@{e.version}" for e in executors.values()),
        f"env:python={sys.version_info.major}.{sys.version_info.minor}",
        f"env:platform={sys.platform}",
    ]


def _encode(v: str | int | bool) -> Any:
    if isinstance(v, bool):
        return pb.Value(flag=v)
    return pb.Value(number=v) if isinstance(v, int) else pb.Value(text=v)


class _Lease:
    """Keeps one lease alive and signals when work must stop."""

    def __init__(self, w: "RemoteWorker", ref: Any, since: float) -> None:
        self.w, self.ref = w, ref
        self.expires = since + w.lease
        self.stop, self.done = threading.Event(), threading.Event()
        self.lost = self.canceled = self.abandoned = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def renew(self, budget: float = 0) -> None:
        sent = time.monotonic()
        r = self.w.call("RenewLease", self.ref, deadline=max(self.w.beat, 1.0), budget=budget)
        if r.draining:
            self.w.draining.set()
        if r.status == pb.RenewReply.OK:
            self.expires = sent + self.w.lease
        elif r.status == pb.RenewReply.CANCEL:
            self.expires = sent + self.w.lease
            self.canceled = True
            self.stop.set()
        else:
            self.lose()

    def lose(self) -> None:
        self.lost = True
        self.stop.set()

    def abandon(self) -> None:
        self.abandoned = True
        self.stop.set()

    def _run(self) -> None:
        wait = self.w.beat
        while not self.done.wait(wait):
            try:
                self.renew()
                wait = self.w.beat
            except Unavailable:
                wait = self.w.beat / 3
                if time.monotonic() >= self.expires:
                    self.lose()
            except Rejected:
                self.lose()
            if self.lost:
                return

    def close(self) -> None:
        self.done.set()
        if self.thread.is_alive():
            self.thread.join()


class RemoteWorker:
    def __init__(self, address: str, enroll_token: str, executors: Mapping[str, TestExecutor],
                 *, name: str = "worker", concurrency: int = 1,
                 labels: list[str] | None = None, ca: bytes | None = None,
                 deadline: float = 10.0, transfer_deadline: float = 120.0,
                 retry_budget: float = 60.0, drain_grace: float = 300.0,
                 failpoint: Callable[[str], None] = lambda _: None) -> None:  # fmt: skip
        require_tls_off_host(address, ca is not None)
        opts = [*OPTIONS, ("grpc.initial_reconnect_backoff_ms", 200),
                ("grpc.max_reconnect_backoff_ms", 2000),
                ("grpc.min_reconnect_backoff_ms", 200)]  # fmt: skip
        self.channel = (grpc.secure_channel(address, grpc.ssl_channel_credentials(ca), opts)
                        if ca else grpc.insecure_channel(address, opts))  # fmt: skip
        self.stub = rpc.WorkerServiceStub(self.channel)
        self.token, self.executors, self.name = enroll_token, executors, name
        self.concurrency = concurrency
        self.labels = labels if labels is not None else capabilities(executors)
        self.deadline, self.transfer, self.budget = deadline, transfer_deadline, retry_budget
        self.drain_grace, self.failpoint = drain_grace, failpoint
        self.draining = threading.Event()
        self.id = ""
        self.cfg = pb.RegisterReply()
        self.lease = self.beat = self.poll = 1.0
        self._active: dict[int, _Lease] = {}
        self._abandoning = self.hurry = False
        self._cache: dict[str, Source] = {}
        self._lock = threading.Lock()
        self.outcomes: list[str] = []  # recent completion statuses, for tests and logs

    # -- transport --------------------------------------------------------

    def call(
        self,
        method: str,
        req: Any,
        *,
        deadline: float | None = None,
        budget: float | None = None,
        stream: Callable[[Any], Any] | None = None,
    ) -> Any:
        """Invoke an idempotent RPC, retrying ambiguous failures within a time budget."""
        end = time.monotonic() + (self.budget if budget is None else budget)
        meta: tuple[tuple[str, str], ...] = (("authorization", f"Bearer {self.token}"),)
        if tp := tel.current_header():
            meta += (("traceparent", tp),)
        delay = 0.1
        while True:
            try:
                arg = req() if callable(req) else req
                r = getattr(self.stub, method)(arg, timeout=deadline or self.deadline,
                                               metadata=meta)  # fmt: skip
                return stream(r) if stream else r
            except grpc.RpcError as exc:
                err: Any = exc
                if err.code() not in RETRYABLE:
                    raise Rejected(err.code(), err.details()) from None
                if time.monotonic() + delay > end:
                    raise Unavailable(f"{method}: {err.code().name}") from None
            time.sleep(delay * random.uniform(0.5, 1.0))
            delay = min(delay * 2, 2.0)

    def register(self) -> None:
        r = self.call(
            "RegisterWorker",
            pb.RegisterRequest(
                name=self.name, capabilities=self.labels, max_concurrency=self.concurrency
            ),
        )
        self.id, self.token, self.cfg = r.worker_id, r.session_token, r
        self.lease, self.beat, self.poll = r.lease_ms / 1e3, r.heartbeat_ms / 1e3, r.poll_ms / 1e3
        self.concurrency = r.max_concurrency

    def close(self) -> None:
        self.channel.close()

    # -- one task ---------------------------------------------------------

    def acquire(self) -> Any:
        wait = self.cfg.acquire_wait_ms
        req = pb.AcquireRequest(request_id=uuid.uuid4().hex, wait_ms=wait)
        r = self.call("AcquireTask", req, deadline=self.deadline + wait / 1000)
        if r.status == pb.AcquireReply.DRAINING:
            self.draining.set()
        return r.assignment if r.status == pb.AcquireReply.ASSIGNED else None

    def _source(self, a: Any) -> Source:
        with self._lock:
            if hit := self._cache.get(a.source_digest):
                return hit
        if not 0 < a.source_bytes <= MAX_BUNDLE:
            raise InputError("source bundle size out of range")

        def collect(stream: Any) -> bytes:
            buf = bytearray()
            for c in stream:
                buf += c.data
                if len(buf) > a.source_bytes:
                    stream.cancel()
                    raise InputError("source bundle is larger than announced")
            return bytes(buf)

        with tel.span("source.fetch", kind="client", bytes=a.source_bytes):
            data = self.call("FetchSource", a.lease, deadline=self.transfer, budget=self.lease,
                             stream=collect)  # fmt: skip
            src = unpack_source(data, a.source_digest)
        with self._lock:
            if len(self._cache) >= 2:
                self._cache.clear()
            self._cache[a.source_digest] = src
        return src

    def _upload(self, ref: Any, art: Any, data: bytes) -> None:
        def parts() -> Iterator[Any]:
            yield pb.UploadChunk(header=pb.UploadHeader(lease=ref, artifact=art))
            for c in chunks(data):
                yield pb.UploadChunk(data=c)

        with tel.span("artifact.upload", kind="client", bytes=len(data)), \
                tel.timed("artifact_upload.duration"):  # fmt: skip
            got = self.call("UploadArtifact", parts, deadline=self.transfer, budget=self.lease)
        if got.digest != art.digest:
            raise InputError("coordinator stored a different artifact")

    def _execute(self, a: Any, lease: _Lease, out: Path) -> ExecutionResult:
        t = a.task
        ex = self.executors.get(t.executor)
        if ex is None or ex.version != t.executor_version:
            return ExecutionResult(Outcome.UNSUPPORTED, "executor version unavailable")
        if why := ex.validate(tuple(t.args), dict(t.environment)):
            return ExecutionResult(Outcome.UNSUPPORTED, why)
        try:
            tree, blobs = self._source(a)
        except ChangeSafetyError as exc:
            return ExecutionResult(Outcome.INFRA_FAILED, f"source transfer failed: {exc}")
        if lease.stop.is_set():
            return ExecutionResult(Outcome.CANCELED, "stopped before execution")
        spec = {
            "id": t.id,
            "executor": t.executor,
            "executor_version": t.executor_version,
            "args": list(t.args),
            "timeout_seconds": t.timeout_seconds,
            "environment": dict(t.environment),
            "allowed_skips": list(t.allowed_skips),
            "source_roots": list(t.source_roots),
        }
        with cancel_on(lease.stop):
            return execute_task(spec, {t.executor: ex}, tree, blobs, out)

    def _report(self, a: Any, res: ExecutionResult, out: Path, started: str,
                clock: float) -> Any:  # fmt: skip
        req = pb.CompleteRequest(
            lease=a.lease, revision=a.revision, outcome=str(res.outcome),
            reason=res.reason[:4000], collected=res.collected,
            cases=[pb.Case(id=c.id, path=c.path, outcome=c.outcome, detail=c.detail)
                   for c in res.cases],
            environment=dict(res.environment),
            framework={k: _encode(v) for k, v in res.framework.items()},
            started_at=started, finished_at=now(),
            duration_ms=round((time.monotonic() - clock) * 1000),
            final=res.final, cleanup_failed=res.cleanup_failed,
        )  # fmt: skip
        if res.exit_code is not None:
            req.exit_code = res.exit_code
        try:
            files = {n: (out / n).read_bytes() for n in res.files}
            sizes = [len(d) for d in files.values()]
            if (len(files) > self.cfg.max_artifacts or sum(sizes) > self.cfg.max_attempt_bytes
                    or any(s > self.cfg.max_artifact_bytes for s in sizes)
                    or not all(ARTIFACT_NAME.fullmatch(n) for n in files)):  # fmt: skip
                raise InputError("artifacts exceed the coordinator's limits")
            if req.ByteSize() > MAX_MESSAGE - 65536:
                raise InputError("result exceeds the message limit")
            for n, data in files.items():
                art = pb.ArtifactRef(name=n, digest=sha256(data), size=len(data))
                self._upload(a.lease, art, data)
                req.artifacts.append(art)
        except (InputError, Rejected) as exc:
            if isinstance(exc, Rejected) and exc.code == grpc.StatusCode.FAILED_PRECONDITION:
                raise
            # Keep a real test failure; anything else becomes an infrastructure failure.
            if res.outcome != Outcome.TEST_FAILED:
                req.outcome = str(Outcome.INFRA_FAILED)
            req.reason = f"{req.reason[:3000]}; artifacts not stored: {exc}"[:4000]
            del req.artifacts[:]
            if req.ByteSize() > MAX_MESSAGE - 65536:
                del req.cases[:]
        return req

    def run_once(self) -> bool:
        sent = time.monotonic()
        a = self.acquire()
        if a is None:
            return False
        lease = _Lease(self, a.lease, sent)
        key = threading.get_ident()
        with self._lock:
            self._active[key] = lease
            if self._abandoning:
                lease.abandon()
        ref = a.lease
        with tel.adopt(tel.parse(a.traceparent), run_id=ref.run_id, task_id=ref.task_id,
                       attempt=ref.attempt, worker_id=self.id), \
                tel.span("worker.attempt", run_id=ref.run_id, task_id=ref.task_id,
                         attempt=ref.attempt, worker_id=self.id) as sp:  # fmt: skip
            self._guarded(a, lease, key, sp)
        return True

    def _guarded(self, a: Any, lease: _Lease, key: int, sp: tel.Span) -> None:
        try:
            self._run(a, lease)
        except Unavailable as exc:
            sp.fail("unavailable")
            log.warning("giving up on %s: %s", a.task.id, exc)
        except Rejected as exc:
            sp.fail(exc.code.name)
            log.warning("attempt %s rejected: %s", a.task.id, exc,
                        extra={"fields": {"code": exc.code.name}})  # fmt: skip
        finally:
            lease.close()
            with self._lock:
                self._active.pop(key, None)

    def _run(self, a: Any, lease: _Lease) -> None:
        started, clock = now(), time.monotonic()
        lease.renew(self.lease)
        if lease.lost:
            return
        with tempfile.TemporaryDirectory(prefix="cs-out-", ignore_cleanup_errors=True) as tmp:
            out = Path(tmp) / "out"
            if lease.canceled:
                res = ExecutionResult(Outcome.CANCELED, "run canceled")
            else:
                lease.thread.start()
                self.failpoint("execute:before")
                res = self._execute(a, lease, out)
            if lease.lost:
                log.warning("lease lost for %s; discarding result", a.task.id)
                return
            if lease.abandoned and not lease.canceled and res.outcome == Outcome.CANCELED:
                res = ExecutionResult(Outcome.INFRA_FAILED, "worker shut down during execution",
                                      environment=res.environment)  # fmt: skip
            req = self._report(a, res, out, started, clock)
        self.failpoint("complete:before")
        lease.close()
        if lease.lost:
            return
        with tel.span("complete", kind="client", outcome=req.outcome):
            status = pb.CompleteReply.Status.Name(self.call("CompleteAttempt", req).status)
        self.outcomes = [*self.outcomes[-99:], status]
        log.info("%s %s -> %s", a.task.id, req.outcome, status,
                 extra={"fields": {"event": "attempt_reported", "outcome": req.outcome,
                                   "status": status}})  # fmt: skip

    # -- lifecycle --------------------------------------------------------

    def _slot(self, errors: list[Exception]) -> None:
        while not self.draining.is_set():
            began = time.monotonic()
            try:
                if self.run_once():
                    continue
                waited = self.cfg.acquire_wait_ms / 1000
                if waited and time.monotonic() - began >= waited * 0.8:
                    continue  # the server already waited for us
            except Unavailable as exc:
                log.warning("coordinator unavailable: %s", exc)
            except Exception as exc:
                errors.append(exc)
                self.draining.set()
                return
            self.draining.wait(self.poll * random.uniform(0.8, 1.2))

    def serve(self) -> None:
        """Run until drained. In-flight tasks get `drain_grace` seconds to finish."""
        if not self.id:
            self.register()
        errors: list[Exception] = []
        slots = [threading.Thread(target=self._slot, args=(errors,), daemon=True)
                 for _ in range(self.concurrency)]  # fmt: skip
        for s in slots:
            s.start()
        while not self.draining.wait(0.2):
            pass
        try:
            self.call("DrainWorker", pb.DrainRequest(), budget=min(self.budget, 5))
        except ChangeSafetyError as exc:
            log.warning("could not announce drain: %s", exc)
        end = time.monotonic() + self.drain_grace
        for s in slots:
            while s.is_alive() and not self.hurry and time.monotonic() < end:
                s.join(0.1)
        if any(s.is_alive() for s in slots):
            self.abandon()
            for s in slots:
                s.join(self.budget + self.deadline)
        if errors:
            raise errors[0]

    def abandon(self) -> None:
        self.draining.set()
        with self._lock:
            self._abandoning = True
            for lease in self._active.values():
                lease.abandon()

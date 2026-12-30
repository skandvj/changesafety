"""gRPC front end that lets workers reach the coordinator without database access."""

import hmac
import logging
import secrets
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, NoReturn

import psycopg

from changesafety import telemetry as tel
from changesafety.coordinator.service import Coordinator, invalid_artifact
from changesafety.dispatch.local import Dispatch
from changesafety.errors import ChangeSafetyError, InputError, ToolError
from changesafety.executors.contract import CaseResult, ExecutionResult, Outcome, TaskSpec
from changesafety.executors.runner import task_record
from changesafety.remote.artifacts import ArtifactStore, attempt_rel, check_ref
from changesafety.remote.protocol import (
    LABEL,
    MAX_ARTIFACT,
    MAX_ARTIFACTS,
    MAX_ATTEMPT_BYTES,
    MAX_CONCURRENCY,
    MAX_DEADLINE,
    OPTIONS,
    chunks,
    grpc,
    pack_source,
    pb,
    require_tls_off_host,
    rpc,
    sha256,
)
from changesafety.storage.postgres import Conflict, Lease, NotFound, PgStore, WorkerInfo

log = logging.getLogger("changesafety")
Code = grpc.StatusCode

type Recheck = Callable[[TaskSpec, ExecutionResult, Path], str | None]

_REPORTABLE = {str(o) for o in Outcome} - {str(Outcome.SKIPPED)}
_CASES = {"passed", "failed", "error", "skipped", "xfailed", "xpassed"}
_RENEW = {"ok": "OK", "cancel": "CANCEL", "lost": "LOST"}


class _Abort(Exception):
    def __init__(self, code: Any, message: str) -> None:
        super().__init__(message)
        self.code = code


def _fail(code: Any, message: str) -> NoReturn:
    raise _Abort(code, message)


def _status(exc: Exception) -> tuple[Any, str]:
    if isinstance(exc, grpc.RpcError):
        return Code.CANCELLED, "caller went away"
    match exc:
        case _Abort():
            return exc.code, str(exc)
        case psycopg.OperationalError() | psycopg.errors.DeadlockDetected():
            return Code.UNAVAILABLE, "database unavailable"
        case NotFound():
            return Code.NOT_FOUND, str(exc)
        case Conflict():
            return Code.ALREADY_EXISTS, str(exc)
        case InputError():
            return Code.INVALID_ARGUMENT, str(exc)
        case ToolError():
            log.warning("tool error: %s", exc)
            return Code.UNAVAILABLE, "coordinator temporarily unable to serve"
        case _:
            log.error("internal error", exc_info=exc)
            return Code.INTERNAL, "internal error"


def _timestamp(value: str) -> str:
    try:
        if len(value) > 40 or datetime.fromisoformat(value).tzinfo is None:
            raise ValueError
    except ValueError:
        raise InputError("malformed timestamp") from None
    return value


def _value(v: Any) -> str | int | bool:
    kind = v.WhichOneof("v")
    if kind is None:
        raise InputError("empty framework value")
    out: str | int | bool = getattr(v, kind)
    return out


def decode_result(req: Any, spec: dict[str, Any]) -> ExecutionResult:
    if req.outcome not in _REPORTABLE:
        raise InputError("outcome cannot be reported by a worker")
    if len(req.reason) > 4000 or req.collected < 0 or req.duration_ms < 0:
        raise InputError("result field out of range")
    if len(req.environment) > 32 or len(req.framework) > 32:
        raise InputError("too many metadata entries")
    cases = tuple(CaseResult(c.id, c.path, c.outcome, c.detail) for c in req.cases)
    if any(c.outcome not in _CASES for c in cases):
        raise InputError("unknown case outcome")
    names = [a.name for a in req.artifacts]
    if len(names) > MAX_ARTIFACTS or len(set(names)) != len(names):
        raise InputError("too many or duplicate artifacts")
    for a in req.artifacts:
        check_ref(a.name, a.digest, a.size)
    if req.outcome == Outcome.SUCCESS:
        allowed = set(spec["allowed_skips"])
        if (not any(c.outcome == "passed" for c in cases)
                or any(c.outcome in ("failed", "error") for c in cases)
                or any(c.outcome != "passed" and c.id not in allowed for c in cases)
                or req.collected < 1):  # fmt: skip
            raise InputError("SUCCESS is not supported by the reported cases")
    return ExecutionResult(
        Outcome(req.outcome), req.reason,
        req.exit_code if req.HasField("exit_code") else None,
        cases, req.collected, dict(sorted(req.environment.items())), tuple(names),
        {k: _value(v) for k, v in sorted(req.framework.items())},
        req.final, req.cleanup_failed,
    )  # fmt: skip


class WorkerService:
    def __init__(self, coord: Coordinator, enroll_token: str, *, poll: float = 0.5,
                 rechecks: Mapping[str, Recheck] | None = None,
                 dispatch: Dispatch | None = None, wait: float = 5.0,
                 failpoint: Callable[[str], None] = lambda _: None) -> None:  # fmt: skip
        if len(enroll_token) < 16:
            raise InputError("worker token must be at least 16 characters")
        self.coord, self.enroll, self.poll = coord, enroll_token, poll
        self.rechecks = dict(rechecks or {})
        self.failpoint = failpoint
        self.dispatch, self.wait_ms = dispatch, round(min(wait, 5.0) * 1000)
        self.artifacts = ArtifactStore(coord.cfg.state_dir)
        self._sources: OrderedDict[str, tuple[str, bytes]] = OrderedDict()
        self._lock = threading.Lock()

    # -- plumbing ---------------------------------------------------------

    @property
    def store(self) -> PgStore:
        return self.coord.store

    @staticmethod
    def _bearer(ctx: Any) -> str:
        left = ctx.time_remaining()
        if left is None or left > MAX_DEADLINE + 5:
            _fail(Code.INVALID_ARGUMENT, f"calls need a deadline of at most {MAX_DEADLINE:.0f}s")
        for k, v in ctx.invocation_metadata():
            if k == "authorization" and v.startswith("Bearer "):
                return str(v[7:])
        _fail(Code.UNAUTHENTICATED, "missing credentials")

    def _worker(self, ctx: Any) -> WorkerInfo:
        wid, _, secret = self._bearer(ctx).partition(".")
        w: WorkerInfo | None = self.store.worker(wid) if LABEL.fullmatch(wid) else None
        if w is None or not hmac.compare_digest(w.secret_hash, sha256(secret.encode())):
            _fail(Code.UNAUTHENTICATED, "invalid credentials")
        return w

    def _attempt(self, w: WorkerInfo, ref: Any) -> tuple[Lease, dict[str, Any] | None, bool]:
        if not (LABEL.fullmatch(ref.run_id) and 0 < len(ref.task_id) <= 500
                and "\0" not in ref.task_id and 0 < ref.attempt < 1000):  # fmt: skip
            raise InputError("malformed lease reference")
        found: tuple[Lease, dict[str, Any] | None, bool] | None = self.store.find_attempt(
            ref.run_id, ref.task_id, ref.attempt, ref.fencing_token, w.id
        )
        if found is None:
            _fail(Code.PERMISSION_DENIED, "this attempt does not belong to the caller")
        return found

    @staticmethod
    def _trace(lease: Lease, ctx: Any) -> tel.TraceContext:
        own = tel.attempt_context(lease.run_id, lease.position, lease.attempt)
        sent = next((v for k, v in ctx.invocation_metadata() if k == "traceparent"), "")
        return tel.within(sent, own)

    def _live(self, w: WorkerInfo, ref: Any) -> Lease:
        lease, _, live = self._attempt(w, ref)
        if not live:
            _fail(Code.FAILED_PRECONDITION, "lease is no longer held")
        return lease

    def _source(self, revision: str) -> tuple[str, bytes]:
        with self._lock:
            if revision in self._sources:
                self._sources.move_to_end(revision)
                return self._sources[revision]
        data = pack_source(*self.coord.source(revision))
        entry = (sha256(data), data)
        with self._lock:
            self._sources[revision] = entry
            while len(self._sources) > 4:
                self._sources.popitem(last=False)
        return entry

    # -- handlers ---------------------------------------------------------

    def register(self, req: Any, ctx: Any) -> Any:
        if not hmac.compare_digest(self._bearer(ctx).encode(), self.enroll.encode()):
            _fail(Code.UNAUTHENTICATED, "invalid credentials")
        caps = sorted(set(req.capabilities))
        if not caps or len(caps) > 64 or not all(LABEL.fullmatch(c) for c in [req.name, *caps]):
            raise InputError("invalid worker name or capabilities")
        if not 1 <= req.max_concurrency <= MAX_CONCURRENCY:
            raise InputError(f"concurrency must be between 1 and {MAX_CONCURRENCY}")
        secret = secrets.token_urlsafe(32)
        wid = self.store.register_worker(req.name, sha256(secret.encode()), caps,
                                         req.max_concurrency)  # fmt: skip
        lease_ms = round(self.store.settings.lease_seconds * 1000)
        return pb.RegisterReply(
            worker_id=wid, session_token=f"{wid}.{secret}", lease_ms=lease_ms,
            heartbeat_ms=max(lease_ms // 3, 10), poll_ms=round(self.poll * 1000),
            max_concurrency=req.max_concurrency, max_artifact_bytes=MAX_ARTIFACT,
            max_attempt_bytes=MAX_ATTEMPT_BYTES, max_artifacts=MAX_ARTIFACTS,
            acquire_wait_ms=self.wait_ms if self.dispatch else 0,
        )  # fmt: skip

    def acquire(self, req: Any, ctx: Any) -> Any:
        w = self._worker(ctx)
        if not LABEL.fullmatch(req.request_id):
            raise InputError("malformed request id")
        if self.dispatch:
            budget = min(max(req.wait_ms, 0) / 1000, self.wait_ms / 1000,
                         ctx.time_remaining() - 1)  # fmt: skip
            lease, draining = self.dispatch.acquire(w.id, req.request_id, max(budget, 0))
        else:
            lease, draining = self.store.claim_for(w.id, req.request_id)
        if lease is None:
            return pb.AcquireReply(status="DRAINING" if draining else "NO_WORK")
        plan = self.store.plan_for_run(lease.run_id)
        t, rev = plan["tasks"][lease.position], plan["inputs"]["head"]
        refusal = self.coord.refusal(plan, t)
        source = ("", b"")
        up = tel.attempt_context(lease.run_id, lease.position, lease.attempt)
        if refusal is None:
            try:
                with tel.span("source.prepare", up, kind="server"):
                    source = self._source(rev)
            except InputError as exc:
                refusal = ExecutionResult(Outcome.INFRA_FAILED, str(exc))
        if refusal is not None:
            rec = task_record(t, refusal, lease.run_id, rev, lease.position, lease.attempt,
                              "", time.monotonic(), Path(), "")  # fmt: skip
            rec["started_at"] = rec["finished_at"]
            self.store.complete(lease, rec)
            self._ack(lease)
            return pb.AcquireReply(status="NO_WORK")
        return pb.AcquireReply(status="ASSIGNED", assignment=pb.Assignment(
            lease=pb.LeaseRef(run_id=lease.run_id, task_id=lease.task_id,
                              attempt=lease.attempt, fencing_token=lease.token),
            task=pb.TaskSpec(**{k: t[k] for k in (
                "id", "executor", "executor_version", "args", "timeout_seconds",
                "environment", "allowed_skips")}, source_roots=t.get("source_roots", [])),
            plan_id=plan["plan_id"], revision=rev, source_digest=source[0],
            source_bytes=len(source[1]),
            traceparent=up.header() if tel.enabled() else "",
        ))  # fmt: skip

    def renew(self, ref: Any, ctx: Any) -> Any:
        w = self._worker(ctx)
        lease, _, _ = self._attempt(w, ref)
        status = self.store.heartbeat(lease)
        self.store.seen(w.id)
        return pb.RenewReply(status=_RENEW[status], draining=w.draining)

    def fetch(self, ref: Any, ctx: Any) -> Iterator[Any]:
        lease = self._live(self._worker(ctx), ref)
        with tel.span("rpc.fetch_source", self._trace(lease, ctx) if tel.enabled() else None,
                      kind="server"):  # fmt: skip
            _, data = self._source(self.store.plan_for_run(lease.run_id)["inputs"]["head"])
        for part in chunks(data):
            yield pb.Chunk(data=part)

    def upload(self, stream: Iterator[Any], ctx: Any) -> Any:
        w = self._worker(ctx)
        first = next(stream, None)
        if first is None or first.WhichOneof("part") != "header":
            raise InputError("upload must start with a header")
        lease = self._live(w, first.header.lease)
        a = first.header.artifact

        def body() -> Iterator[bytes]:
            for msg in stream:
                if msg.WhichOneof("part") != "data":
                    raise InputError("unexpected upload message")
                yield msg.data

        with tel.span("rpc.upload_artifact", self._trace(lease, ctx) if tel.enabled() else None,
                      kind="server", bytes=a.size):  # fmt: skip
            self.artifacts.put(lease, a.name, a.digest, a.size, body())
        return a

    def complete(self, req: Any, ctx: Any) -> Any:
        lease, prior, live = self._attempt(self._worker(ctx), req.lease)
        if not tel.observing():
            return self._complete(req, lease, prior, live)
        with tel.adopt(self._trace(lease, ctx), run_id=lease.run_id, task_id=lease.task_id,
                       attempt=lease.attempt, worker_id=lease.worker), \
                tel.span("rpc.complete", kind="server"):  # fmt: skip
            return self._complete(req, lease, prior, live)

    def _complete(self, req: Any, lease: Lease, prior: dict[str, Any] | None, live: bool) -> Any:
        if prior is None and not live:
            # Let the store record the rejection; nothing else is inspected.
            self.store.complete(lease, {})
            self._ack(lease)
            return pb.CompleteReply(status="REJECTED")
        plan = self.store.plan_for_run(lease.run_id)
        t, rev = plan["tasks"][lease.position], plan["inputs"]["head"]
        if req.revision != rev:
            raise InputError("result is for a different revision")
        res = decode_result(req, t)
        rel = attempt_rel(lease)
        bare = replace(res, files=())
        rec = task_record(t, bare, lease.run_id, rev, lease.position, lease.attempt,
                          _timestamp(req.started_at), 0.0, Path(), rel)  # fmt: skip
        rec.update(finished_at=_timestamp(req.finished_at), duration_ms=req.duration_ms,
                   artifacts=[{"path": f"{rel}/{a.name}", "bytes": a.size, "digest": a.digest}
                              for a in req.artifacts])  # fmt: skip
        if prior is not None:
            # Replay: judge against what was stored, even if files were since removed.
            if prior != rec and prior["reason"].startswith("artifact invalid: "):
                rec = invalid_artifact(rec, prior["reason"].removeprefix("artifact invalid: "))
            status = self.store.complete(lease, rec)
        else:
            status = self.coord.complete(lease, self._verify(t, res, lease, rec))
        self._ack(lease)
        return pb.CompleteReply(status=status.upper())

    def _ack(self, lease: Lease) -> None:
        if self.dispatch:
            self.dispatch.ack(lease)

    def _verify(self, t: dict[str, Any], res: ExecutionResult, lease: Lease,
                rec: dict[str, Any]) -> dict[str, Any]:  # fmt: skip
        folder = self.artifacts.run_dir(lease.run_id) / attempt_rel(lease)
        for a in rec["artifacts"]:
            p = folder / a["path"].rpartition("/")[2]
            if p.is_file() and p.stat().st_size != a["bytes"]:
                return invalid_artifact(rec, a["path"])
        check = self.rechecks.get(t["executor"])
        if check and all((folder / n).is_file() for n in res.files):
            spec = TaskSpec(t["id"], t["executor"], t["executor_version"], tuple(t["args"]),
                            t["timeout_seconds"], t["environment"],
                            tuple(t["allowed_skips"]),
                            tuple(t.get("source_roots", ())))  # fmt: skip
            if problem := check(spec, res, folder):
                return invalid_artifact(rec, problem)
        return rec

    def drain(self, _: Any, ctx: Any) -> Any:
        return pb.DrainReply(active_leases=self.store.drain_worker(self._worker(ctx).id))


def _bind(service: WorkerService) -> Any:
    class Servicer(rpc.WorkerServiceServicer):  # type: ignore[misc]
        pass

    def unary(name: str) -> Callable[..., Any]:
        handler = getattr(service, name)

        def call(_: Any, req: Any, ctx: Any) -> Any:
            try:
                service.failpoint(f"{name}:before")
                reply = handler(req, ctx)
                service.failpoint(f"{name}:after")
                return reply
            except Exception as exc:
                ctx.abort(*_status(exc))

        return call

    def fetch(_: Any, req: Any, ctx: Any) -> Iterator[Any]:
        try:
            service.failpoint("fetch:before")
            yield from service.fetch(req, ctx)
        except Exception as exc:
            ctx.abort(*_status(exc))

    for method, name in (("RegisterWorker", "register"), ("AcquireTask", "acquire"),
                         ("RenewLease", "renew"), ("UploadArtifact", "upload"),
                         ("CompleteAttempt", "complete"), ("DrainWorker", "drain")):  # fmt: skip
        setattr(Servicer, method, unary(name))
    Servicer.FetchSource = fetch
    return Servicer()


class RemoteServer:
    """Owns the gRPC listener and the background reaper."""

    def __init__(self, service: WorkerService, address: str = "127.0.0.1:0", *,
                 tls: tuple[bytes, bytes] | None = None, reap_every: float = 1.0,
                 orphan_grace: float = 3600) -> None:  # fmt: skip
        require_tls_off_host(address, tls is not None)
        self.service, self.reap_every, self.orphan_grace = service, reap_every, orphan_grace
        size = 96 if service.dispatch else 32  # waiting acquires each hold a thread
        self._pool = ThreadPoolExecutor(size)
        self._server = grpc.server(self._pool, options=OPTIONS, maximum_concurrent_rpcs=size * 2)
        rpc.add_WorkerServiceServicer_to_server(_bind(service), self._server)
        try:
            if tls:
                port = self._server.add_secure_port(address, grpc.ssl_server_credentials([tls]))
            else:
                port = self._server.add_insecure_port(address)
        except RuntimeError:
            port = 0
        if not port:
            raise InputError(f"cannot listen on {address}")
        self.port: int = port
        self._stop = threading.Event()
        self._reaper = threading.Thread(target=self._reap, daemon=True)

    def _reap(self) -> None:
        last_sweep = float("-inf")
        store = self.service.store
        while not self._stop.wait(self.reap_every):
            try:
                store.reap()
                if time.monotonic() - last_sweep > 600:
                    self.service.artifacts.sweep(store.attempt_referenced, self.orphan_grace)
                    last_sweep = time.monotonic()
            except (psycopg.Error, ChangeSafetyError, OSError) as exc:
                log.warning("reaper: %s", exc)

    def start(self) -> "RemoteServer":
        self._server.start()
        self._reaper.start()
        if self.service.dispatch:
            self.service.dispatch.start()
        return self

    def stop(self, grace: float = 2.0) -> None:
        self._stop.set()
        self._reaper.join()
        if self.service.dispatch:
            self.service.dispatch.halt()
        self._server.stop(grace).wait()
        if self.service.dispatch:
            self.service.dispatch.stop()
        self._pool.shutdown(wait=True, cancel_futures=True)

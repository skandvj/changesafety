"""Optional tracing, metrics, and structured logs.

This module uses only the standard library and does nothing until a backend is
installed. Every call into the backend is guarded, so a telemetry failure can
never change what the caller does or returns.

Never pass reasons, error messages, paths, arguments, or test output as
attributes. Only identifiers, counts, and fixed vocabularies belong here.
"""

import hashlib
import logging
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

type Attr = str | int | float | bool
type Attrs = Mapping[str, Attr]

log = logging.getLogger("changesafety")

# -- trace context ----------------------------------------------------------

_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})")


@dataclass(frozen=True)
class TraceContext:
    trace_id: int
    span_id: int
    sampled: bool = True

    def header(self) -> str:
        return f"00-{self.trace_id:032x}-{self.span_id:016x}-{'01' if self.sampled else '00'}"


def parse(value: object) -> TraceContext | None:
    """Read a W3C `traceparent`. Anything malformed is ignored."""
    m = _TRACEPARENT.fullmatch(value) if isinstance(value, str) and len(value) == 55 else None
    if m is None:
        return None
    trace, span = int(m[1], 16), int(m[2], 16)
    return TraceContext(trace, span, bool(int(m[3], 16) & 1)) if trace and span else None


def _derive(text: str, size: int) -> int:
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:size]) or 1


def run_context(run_id: str) -> TraceContext:
    """The root span of a run. Derived from the run id, so every process agrees
    on it without shared state, even across restarts."""
    return TraceContext(_derive(f"trace:{run_id}", 16), _derive(f"run:{run_id}", 8))


def attempt_context(run_id: str, position: int, attempt: int) -> TraceContext:
    return TraceContext(run_context(run_id).trace_id,
                        _derive(f"attempt:{run_id}/{position}/{attempt}", 8))  # fmt: skip


def within(value: object, fallback: TraceContext) -> TraceContext:
    """Accept a received context only if it belongs to this run's trace."""
    got = parse(value)
    return got if got and got.trace_id == fallback.trace_id and got.sampled else fallback


# -- metric catalog ---------------------------------------------------------

_OUTCOMES = frozenset({"SUCCESS", "TEST_FAILED", "INFRA_FAILED", "TIMED_OUT", "UNSUPPORTED",
                       "CANCELED", "SKIPPED", "REFUSED", "EXPIRED"})  # fmt: skip
LABELS: dict[str, frozenset[str]] = {
    "outcome": _OUTCOMES,
    "state": frozenset({"PASSED", "FAILED", "INCONCLUSIVE", "ERROR", "CANCELED",
                        "READY", "LEASED", "RETRY_WAIT"}),
    "executor": frozenset({"pytest", "failspec"}),
    "reason": frozenset({"stale", "conflict", "infra", "expired"}),
    "result": frozenset({"passed", "failed", "error"}),
    "assertion": frozenset({"baseline", "responses", "workload", "latency", "recovery",
                            "cleanup", "one_record_per_key", "acknowledged_records_stored"}),
    "kind": frozenset({
        "unresolved_import", "ambiguous_module", "ambiguous_import",
        "invalid_relative_import", "unimportable_path", "dynamic_import", "parse_error",
        "oversized_source", "symlink", "gitlink", "unsupported_mode", "unowned_path",
        "component_without_checks", "global_manifest_change", "empty_source_root",
        "unsupported_artifact", "dangling_dependency"}),
    "event": frozenset({"published", "publish_failures", "redis_errors", "delivered",
                        "stale", "reclaimed", "dropped", "passed_on", "fallback_polls"}),
    "side": frozenset({"base", "head"}),
}  # fmt: skip

# name -> (instrument, unit, allowed labels)
METRICS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "runs": ("counter", "1", ("state",)),
    "attempts": ("counter", "1", ("outcome", "executor")),
    "retries": ("counter", "1", ("reason",)),
    "lease_expirations": ("counter", "1", ()),
    "rejected_completions": ("counter", "1", ("reason",)),
    "coverage_gaps": ("counter", "1", ("kind",)),
    "fault_assertions": ("counter", "1", ("assertion", "result")),
    "dispatch_events": ("counter", "1", ("event",)),
    "graph_build.duration": ("histogram", "s", ("side",)),
    "plan.duration": ("histogram", "s", ()),
    "dispatch.lag": ("histogram", "s", ()),
    "execution.duration": ("histogram", "s", ("executor",)),
    "run.duration": ("histogram", "s", ("state",)),
    "recovery.delay": ("histogram", "s", ()),
    "artifact_upload.duration": ("histogram", "s", ()),
    "tasks": ("gauge", "1", ("state",)),
    "oldest_ready.age": ("gauge", "s", ()),
    "worker.capacity": ("gauge", "1", ()),
    "outbox.backlog": ("gauge", "1", ()),
}


def bounded(name: str, labels: Mapping[str, str]) -> dict[str, str]:
    """Keep only declared labels and replace unknown values, which caps cardinality."""
    allowed = METRICS[name][2]
    return {k: (v if (v := labels.get(k, "")) in LABELS[k] else "other") for k in allowed}


# -- backend ----------------------------------------------------------------


class Span(Protocol):
    def set(self, **attrs: Attr) -> None: ...
    def fail(self, kind: str) -> None: ...
    def link(self, ctx: TraceContext | None) -> None: ...


class _NoSpan:
    def set(self, **attrs: Attr) -> None:
        pass

    def fail(self, kind: str) -> None:
        pass

    def link(self, ctx: TraceContext | None) -> None:
        pass


NO_SPAN: Span = _NoSpan()
_NOTHING: AbstractContextManager[Span] = nullcontext(NO_SPAN)


class Backend(Protocol):
    def start(self, name: str, parent: TraceContext | None, attrs: Attrs, kind: str,
              links: Sequence[TraceContext], start_ns: int | None,
              fixed: TraceContext | None) -> tuple[Any, TraceContext]: ...  # fmt: skip
    def end(self, span: Any, end_ns: int | None) -> None: ...
    def record(self, name: str, value: float, labels: dict[str, str]) -> None: ...
    def shutdown(self) -> None: ...


_backend: Backend | None = None
_current: ContextVar[TraceContext | None] = ContextVar("trace", default=None)
_fields: ContextVar[Mapping[str, Attr] | None] = ContextVar("fields", default=None)
_logging = False
failures = 0


def install(backend: Backend | None, *, events: bool = False) -> None:
    global _backend, _logging
    _backend, _logging = backend, events


def enabled() -> bool:
    return _backend is not None


def observing() -> bool:
    """True when events are wanted by either telemetry or structured logs."""
    return _backend is not None or _logging


def guard(fn: Callable[[], object]) -> None:
    global failures
    try:
        fn()
    except Exception:
        failures += 1


def current() -> TraceContext | None:
    return _current.get()


def current_header() -> str:
    ctx = _current.get()
    return ctx.header() if ctx else ""


class _Guarded:
    def __init__(self, span: Any) -> None:
        self.span = span

    def set(self, **attrs: Attr) -> None:
        guard(lambda: self.span.set(**attrs))

    def fail(self, kind: str) -> None:
        guard(lambda: self.span.fail(kind))

    def link(self, ctx: TraceContext | None) -> None:
        if ctx:
            guard(lambda: self.span.link(ctx))


def error_kind(exc: BaseException) -> str:
    return str(getattr(exc, "kind", type(exc).__name__))


def span(name: str, /, parent: TraceContext | None = None, *, kind: str = "internal",
         root: bool = False, **attrs: Attr) -> AbstractContextManager[Span]:  # fmt: skip
    """Time a block. Without a parent or `root`, nothing is recorded."""
    backend = _backend
    if backend is None:
        return _NOTHING
    up = None if root else parent or _current.get()
    if up is None and not root:
        return _NOTHING
    return _span(backend, name, up, attrs, kind)


@contextmanager
def _span(backend: Backend, name: str, up: TraceContext | None, attrs: Attrs,
          kind: str) -> Iterator[Span]:  # fmt: skip
    global failures
    try:
        raw, ctx = backend.start(name, up, attrs, kind, (), None, None)
    except Exception:
        failures += 1
        yield NO_SPAN
        return
    s = _Guarded(raw)
    token = _current.set(ctx)
    try:
        yield s
    except Exception as exc:
        s.fail(error_kind(exc))
        raise
    finally:
        _current.reset(token)
        guard(lambda: backend.end(raw, None))


def past_span(name: str, /, parent: TraceContext | None, seconds: float, *,
              fixed: TraceContext | None = None, links: Sequence[TraceContext] = (),
              error: str = "", ended_ago: float = 0.0, kind: str = "internal",
              **attrs: Attr) -> TraceContext | None:  # fmt: skip
    """Record a span that has already finished."""
    global failures
    backend = _backend
    if backend is None:
        return None
    try:
        end = time.time_ns() - int(max(ended_ago, 0) * 1e9)
        raw, ctx = backend.start(name, parent, attrs, kind, links,
                                 end - int(max(seconds, 0) * 1e9), fixed)  # fmt: skip
        if error:
            raw.fail(error)
        backend.end(raw, end)
        return ctx
    except Exception:
        failures += 1
        return None


@contextmanager
def adopt(ctx: TraceContext | None, **fields: Attr) -> Iterator[None]:
    """Continue a trace and attach correlation fields to logs in this block."""
    t1 = _current.set(ctx if _backend is not None else None)
    t2 = _fields.set({**(_fields.get() or {}), **fields})
    try:
        yield
    finally:
        _fields.reset(t2)
        _current.reset(t1)


def log_fields() -> dict[str, Attr]:
    out = dict(_fields.get() or {})
    if ctx := _current.get():
        out["trace_id"], out["span_id"] = f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"
    return out


def record(name: str, value: float = 1, /, **labels: str) -> None:
    backend = _backend
    if backend is not None:
        guard(lambda: backend.record(name, value, bounded(name, labels)))


@contextmanager
def _timed(metric: str, labels: dict[str, str]) -> Iterator[None]:
    t0 = time.monotonic()
    try:
        yield
    finally:
        record(metric, time.monotonic() - t0, **labels)


def timed(metric: str, /, **labels: str) -> AbstractContextManager[None]:
    return nullcontext() if _backend is None else _timed(metric, labels)


def event(name: str, /, level: int = logging.INFO, **fields: Attr) -> None:
    """A structured log line. Emitted only when structured logging is on."""
    if _logging:
        guard(lambda: log.log(level, name, extra={"fields": fields}))


def coverage_gaps(flags: Sequence[Mapping[str, Any]]) -> None:
    for f in flags:
        if f["code"] == "residual_gap":
            record("coverage_gaps", kind=str(f["subject"]).split(" ")[0])


def fault_assertions(cases: Sequence[Mapping[str, Any]]) -> None:
    if _backend is None:
        return
    for c in cases:
        record("fault_assertions", assertion=str(c["id"]).rpartition("/")[2],
               result=str(c["outcome"]))  # fmt: skip

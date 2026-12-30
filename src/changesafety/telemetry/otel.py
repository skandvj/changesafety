"""OpenTelemetry backend. Providers are private to this module, so libraries
that look for a global provider export nothing on their own."""

import json
import os
import threading
from collections.abc import Sequence
from typing import Any

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    MetricExporter,
    MetricExportResult,
    PeriodicExportingMetricReader,
)
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import Link, NonRecordingSpan, SpanContext, SpanKind, StatusCode

from changesafety.telemetry import METRICS, Attr, Attrs, TraceContext

_KINDS = {"internal": SpanKind.INTERNAL, "server": SpanKind.SERVER, "client": SpanKind.CLIENT,
          "producer": SpanKind.PRODUCER, "consumer": SpanKind.CONSUMER}  # fmt: skip
_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900, 3600)


def _otel(ctx: TraceContext) -> SpanContext:
    flags = trace.TraceFlags(trace.TraceFlags.SAMPLED if ctx.sampled else 0)
    return SpanContext(ctx.trace_id, ctx.span_id, is_remote=True, trace_flags=flags)


class _Ids(RandomIdGenerator):
    """Hands out a chosen id once, on the calling thread."""

    def __init__(self) -> None:
        self.local = threading.local()

    def generate_span_id(self) -> int:
        fixed: TraceContext | None = getattr(self.local, "fixed", None)
        return fixed.span_id if fixed else super().generate_span_id()

    def generate_trace_id(self) -> int:
        fixed: TraceContext | None = getattr(self.local, "fixed", None)
        return fixed.trace_id if fixed else super().generate_trace_id()


class _Span:
    def __init__(self, span: trace.Span) -> None:
        self.span = span

    def set(self, **attrs: Attr) -> None:
        self.span.set_attributes(attrs)

    def fail(self, kind: str) -> None:
        self.span.set_attribute("error.type", kind)
        self.span.set_status(StatusCode.ERROR)

    def link(self, ctx: TraceContext) -> None:
        self.span.add_link(_otel(ctx))


class OtelBackend:
    def __init__(self, service: str, processor: Any, reader: Any) -> None:
        attrs = {} if os.environ.get("OTEL_SERVICE_NAME") else {"service.name": service}
        resource = Resource.create(attrs)
        self._ids = _Ids()
        self.traces = TracerProvider(resource=resource, id_generator=self._ids,
                                     shutdown_on_exit=False)  # fmt: skip
        self.traces.add_span_processor(processor)
        self.tracer = self.traces.get_tracer("changesafety")
        self.meters = MeterProvider([reader], resource=resource, shutdown_on_exit=False)
        meter = self.meters.get_meter("changesafety")
        self._sinks: dict[str, Any] = {}
        for name, (kind, unit, _) in METRICS.items():
            full = f"changesafety.{name}"
            if kind == "counter":
                self._sinks[name] = meter.create_counter(full, unit).add
            elif kind == "histogram":
                self._sinks[name] = meter.create_histogram(
                    full, unit, explicit_bucket_boundaries_advisory=_BUCKETS).record  # fmt: skip
            else:
                self._sinks[name] = meter.create_gauge(full, unit).set

    def start(self, name: str, parent: TraceContext | None, attrs: Attrs, kind: str,
              links: Sequence[TraceContext], start_ns: int | None,
              fixed: TraceContext | None) -> tuple[Any, TraceContext]:  # fmt: skip
        up = trace.set_span_in_context(NonRecordingSpan(_otel(parent))) if parent else Context()
        self._ids.local.fixed = fixed
        try:
            s = self.tracer.start_span(
                name, context=up, kind=_KINDS[kind], attributes=dict(attrs),
                links=[Link(_otel(c)) for c in links], start_time=start_ns,
                record_exception=False, set_status_on_exception=False)  # fmt: skip
        finally:
            self._ids.local.fixed = None
        c = s.get_span_context()
        return _Span(s), TraceContext(c.trace_id, c.span_id, c.trace_flags.sampled)

    def end(self, span: Any, end_ns: int | None) -> None:
        span.span.end(end_time=end_ns)

    def record(self, name: str, value: float, labels: dict[str, str]) -> None:
        self._sinks[name](value, labels)

    def shutdown(self) -> None:
        self.traces.shutdown()
        self.meters.shutdown(timeout_millis=3000)


# -- exporters --------------------------------------------------------------


class _JsonLines:
    def __init__(self, path: str) -> None:
        self.fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self.lock = threading.Lock()

    def write(self, rows: list[dict[str, Any]]) -> None:
        data = "".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows).encode()
        with self.lock:
            if data:
                os.write(self.fd, data)


class _FileSpans(SpanExporter):
    def __init__(self, out: _JsonLines) -> None:
        self.out = out

    def export(self, spans: Sequence[Any]) -> SpanExportResult:
        self.out.write([{
            "type": "span", "service": s.resource.attributes.get("service.name"),
            "name": s.name, "trace_id": f"{s.context.trace_id:032x}",
            "span_id": f"{s.context.span_id:016x}",
            "parent_id": f"{s.parent.span_id:016x}" if s.parent else None,
            "links": [f"{k.context.trace_id:032x}-{k.context.span_id:016x}" for k in s.links],
            "start_ns": s.start_time, "duration_ms": round((s.end_time - s.start_time) / 1e6, 3),
            "error": s.status.status_code == StatusCode.ERROR,
            "attributes": dict(s.attributes or {}),
        } for s in spans])  # fmt: skip
        return SpanExportResult.SUCCESS


class _FileMetrics(MetricExporter):
    def __init__(self, out: _JsonLines) -> None:
        super().__init__()
        self.out = out

    def export(self, metrics_data: Any, timeout_millis: float = 10_000,
               **kwargs: Any) -> MetricExportResult:  # fmt: skip
        rows = []
        for rm in metrics_data.resource_metrics:
            for sm in rm.scope_metrics:
                for m in sm.metrics:
                    for p in m.data.data_points:
                        row = {"type": "metric", "name": m.name, "unit": m.unit,
                               "service": rm.resource.attributes.get("service.name"),
                               "time_ns": p.time_unix_nano,
                               "labels": dict(p.attributes or {})}  # fmt: skip
                        if hasattr(p, "bucket_counts"):
                            row.update(count=p.count, sum=p.sum, min=p.min, max=p.max)
                        else:
                            row["value"] = p.value
                        rows.append(row)
        self.out.write(rows)
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis: float = 10_000) -> bool:
        return True

    def shutdown(self, timeout_millis: float = 30_000, **kwargs: Any) -> None:
        pass


def _build(service: str, spans: Any, metrics: Any, interval: float) -> OtelBackend:
    # A full queue drops spans; it never blocks the caller.
    processor = BatchSpanProcessor(spans, max_queue_size=4096, schedule_delay_millis=2000,
                                   export_timeout_millis=5000)  # fmt: skip
    reader = PeriodicExportingMetricReader(metrics, export_interval_millis=interval * 1000,
                                           export_timeout_millis=5000)  # fmt: skip
    return OtelBackend(service, processor, reader)


def to_file(service: str, path: str) -> OtelBackend:
    out = _JsonLines(path)
    return _build(service, _FileSpans(out), _FileMetrics(out), 30)


def to_otlp(service: str, endpoint: str) -> OtelBackend:
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    timeout = None if os.environ.get("OTEL_EXPORTER_OTLP_TIMEOUT") else 3
    base = endpoint.rstrip("/")
    spans = OTLPSpanExporter(endpoint=f"{base}/v1/traces" if base else None, timeout=timeout)
    metrics = OTLPMetricExporter(endpoint=f"{base}/v1/metrics" if base else None,
                                 timeout=timeout)  # fmt: skip
    return _build(service, spans, metrics, 15)

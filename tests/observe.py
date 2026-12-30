"""In-memory telemetry capture for tests."""

from contextlib import contextmanager

from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from changesafety import telemetry as tel
from changesafety.telemetry.otel import OtelBackend


class Capture:
    def __init__(self):
        self.exporter, self.reader = InMemorySpanExporter(), InMemoryMetricReader()
        self.backend = OtelBackend("test", SimpleSpanProcessor(self.exporter), self.reader)

    @property
    def spans(self):
        return list(self.exporter.get_finished_spans())

    def named(self, name):
        return [s for s in self.spans if s.name == name]

    def one(self, name):
        (s,) = self.named(name)
        return s

    def metrics(self):
        """{(name, sorted labels): value or sample count}"""
        out = {}
        data = self.reader.get_metrics_data()
        for rm in data.resource_metrics if data else []:
            for sm in rm.scope_metrics:
                for m in sm.metrics:
                    for p in m.data.data_points:
                        key = (
                            m.name.removeprefix("changesafety."),
                            tuple(sorted(p.attributes.items())),
                        )
                        out[key] = p.value if hasattr(p, "value") else p.count
        return out

    def metric(self, name, **labels):
        return self.metrics().get((name, tuple(sorted(labels.items()))), 0)

    def dump(self):
        return "\n".join(s.to_json() for s in self.spans) + repr(self.metrics())


@contextmanager
def capture(events=False):
    c = Capture()
    tel.install(c.backend, events=events)
    try:
        yield c
    finally:
        tel.install(None)
        c.backend.shutdown()


class Broken:
    def __getattr__(self, name):
        def fail(*a, **k):
            raise RuntimeError("telemetry is broken")

        return fail

"""Typed, bounded resilience contracts. Contracts name things; they never carry
addresses, commands, or images."""

from dataclasses import dataclass
from typing import Any

from changesafety.analysis.manifest import _Reader, load_yaml
from changesafety.errors import ConfigError
from changesafety.limits import DEFAULT_LIMITS


@dataclass(frozen=True)
class FixtureSpec:
    """What a built-in fixture exposes to contracts."""

    entrypoint: str
    dependencies: tuple[str, ...]
    routes: dict[str, tuple[str, ...]]  # route -> observable fields
    invariants: tuple[str, ...]


FIXTURES = {
    "greenhouse-service": FixtureSpec(
        entrypoint="src/greenhouse/service.py",
        dependencies=("cache", "store"),
        routes={"read-moisture": ("source", "moisture"), "record-watering": ("recorded",)},
        invariants=("one_record_per_key", "acknowledged_records_stored"),
    ),
}
FAULTS = ("latency", "unavailable", "timeout")
STATISTICS = ("p50", "p95", "max")


@dataclass(frozen=True)
class Expect:
    statuses: tuple[int, ...]
    min_percent: int  # share of responses that must match
    fields: dict[str, str]


@dataclass(frozen=True)
class Fault:
    type: str
    target: str
    duration_ms: int
    latency_ms: int = 0


@dataclass(frozen=True)
class Latency:
    statistic: str
    budget_ms: int
    tolerance_percent: int

    @property
    def limit_ms(self) -> int:
        return self.budget_ms * (100 + self.tolerance_percent) // 100


@dataclass(frozen=True)
class Contract:
    name: str
    fixture: str
    route: str
    warmup: int
    baseline_requests: int
    requests: int
    interval_ms: int
    request_timeout_ms: int
    baseline: Expect
    fault: Fault
    during: Expect
    latency: Latency | None
    invariants: tuple[str, ...]
    recovery_ms: int
    repetitions: int
    min_passing: int

    @property
    def worst_case_ms(self) -> int:
        per = ((self.warmup + self.baseline_requests) * self.request_timeout_ms
               + self.fault.duration_ms + self.request_timeout_ms + self.recovery_ms)  # fmt: skip
        return per * self.repetitions


class _C(_Reader):
    def __init__(self) -> None:
        super().__init__(DEFAULT_LIMITS)

    def num(self, d: dict[str, Any], key: str, lo: int, hi: int, what: str,
            default: int | None = None) -> int:  # fmt: skip
        v = d.get(key, default)
        if type(v) is not int or not lo <= v <= hi:
            raise ConfigError(f"{what}.{key} must be an integer from {lo} to {hi}")
        return v

    def pick(self, v: Any, options: Any, what: str) -> str:
        if not isinstance(v, str) or v not in options:
            raise ConfigError(f"{what}: {str(v)[:60]!r} is not allowed "
                              f"(allowed: {', '.join(options)})")  # fmt: skip
        return v

    def expect(self, raw: Any, fields: tuple[str, ...], what: str) -> Expect:
        d = self.mapping(raw, what, {"status"}, {"min_percent", "fields"})
        raw_s = d["status"] if isinstance(d["status"], list) else [d["status"]]
        statuses = self.unique([self.num({"status": s}, "status", 100, 599, what)
                                for s in self.seq(raw_s, what, nonempty=True)], what)  # fmt: skip
        f = d.get("fields", {})
        if not isinstance(f, dict):
            raise ConfigError(f"{what}.fields must be a mapping")
        out = {}
        for k, v in sorted(f.items(), key=lambda kv: str(kv[0])):
            if type(v) not in (str, int, bool):
                raise ConfigError(f"{what}.fields.{k} must be a scalar")
            out[self.pick(k, fields, f"{what}.fields")] = scalar(v)
        return Expect(statuses, self.num(d, "min_percent", 1, 100, what, 100), out)


def scalar(v: object) -> str:
    return str(v).lower() if isinstance(v, bool) else str(v)


def parse_contract(data: bytes) -> Contract:
    r = _C()
    d = r.mapping(load_yaml(data), "contract", {
        "version", "name", "fixture", "workload", "baseline", "fault", "during",
        "recovery_ms", "repetitions"})  # fmt: skip
    r.num(d, "version", 1, 1, "contract")
    fixture = r.pick(d["fixture"], FIXTURES, "fixture")
    fx = FIXTURES[fixture]

    w = r.mapping(d["workload"], "workload", {"route", "requests", "request_timeout_ms"},
                  {"warmup", "baseline_requests", "interval_ms"})  # fmt: skip
    route = r.pick(w["route"], fx.routes, "workload.route")
    fields = fx.routes[route]

    f = r.mapping(d["fault"], "fault", {"type", "target", "duration_ms"}, {"latency_ms"})
    kind = r.pick(f["type"], FAULTS, "fault.type")
    if (kind == "latency") != ("latency_ms" in f):
        raise ConfigError("fault.latency_ms is required for latency faults and only for them")
    fault = Fault(
        kind,
        r.pick(f["target"], fx.dependencies, "fault.target"),
        r.num(f, "duration_ms", 100, 30_000, "fault"),
        r.num(f, "latency_ms", 1, 10_000, "fault") if kind == "latency" else 0,
    )

    a = r.mapping(d["during"], "during", {"status"},
                  {"min_percent", "fields", "latency", "invariants"})  # fmt: skip
    during = r.expect({k: v for k, v in a.items() if k not in ("latency", "invariants")},
                      fields, "during")  # fmt: skip
    latency = None
    if "latency" in a:
        x = r.mapping(a["latency"], "during.latency", {"statistic", "budget_ms"},
                      {"tolerance_percent"})  # fmt: skip
        latency = Latency(r.pick(x["statistic"], STATISTICS, "during.latency.statistic"),
                          r.num(x, "budget_ms", 1, 10_000, "during.latency"),
                          r.num(x, "tolerance_percent", 0, 50, "during.latency", 0))  # fmt: skip
    inv = r.unique([r.pick(i, fx.invariants, "during.invariants")
                    for i in r.seq(a.get("invariants", []), "during.invariants")],
                   "during.invariants")  # fmt: skip
    if inv and route != "record-watering":
        raise ConfigError("during.invariants apply only to record-watering")

    rep = r.mapping(d["repetitions"], "repetitions", {"count", "min_passing"})
    count = r.num(rep, "count", 1, 10, "repetitions")
    c = Contract(
        name=r.ident(d["name"], "name"), fixture=fixture, route=route,
        warmup=r.num(w, "warmup", 0, 50, "workload", 0),
        baseline_requests=r.num(w, "baseline_requests", 1, 100, "workload", 5),
        requests=r.num(w, "requests", 1, 200, "workload"),
        interval_ms=r.num(w, "interval_ms", 0, 5_000, "workload", 0),
        request_timeout_ms=r.num(w, "request_timeout_ms", 50, 10_000, "workload"),
        baseline=r.expect(d["baseline"], fields, "baseline"), fault=fault, during=during,
        latency=latency, invariants=inv,
        recovery_ms=r.num(d, "recovery_ms", 100, 30_000, "contract"),
        repetitions=count, min_passing=r.num(rep, "min_passing", 1, count, "repetitions"),
    )  # fmt: skip
    if latency and latency.limit_ms >= c.request_timeout_ms:
        raise ConfigError("the latency limit must be below workload.request_timeout_ms")
    if c.requests * c.interval_ms >= fault.duration_ms:
        raise ConfigError("the workload cannot fit inside fault.duration_ms")
    if c.worst_case_ms > 600_000:
        raise ConfigError("the contract's worst-case duration exceeds 10 minutes")
    return c

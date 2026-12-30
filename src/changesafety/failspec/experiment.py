"""Runs one contract and judges the recorded observations.

`judge` is pure, so the coordinator can recompute a verdict from evidence.
"""

import http.client
import math
import statistics
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from changesafety.errors import ToolError
from changesafety.executors.contract import CaseResult, Outcome
from changesafety.failspec.contract import Contract, Expect
from changesafety.failspec.fixture import Fixture, Quarantine

type Obs = dict[str, Any]  # {"at_ms", "ms", "status", "fields"}; status 0 = no response


def statistic(values: list[int], name: str) -> int:
    s = sorted(values)
    if name == "max":
        return s[-1]
    q = 0.5 if name == "p50" else 0.95
    return s[max(math.ceil(q * len(s)) - 1, 0)]  # nearest rank


def matches(o: Obs, e: Expect) -> bool:
    return o["status"] in e.statuses and all(o["fields"].get(k) == v for k, v in e.fields.items())


def _share(obs: list[Obs], e: Expect) -> tuple[bool, str]:
    n = sum(matches(o, e) for o in obs)
    ok = bool(obs) and n * 100 >= e.min_percent * len(obs)
    seen = sorted({str(o["status"] or "no-response") for o in obs})
    return ok, f"{n}/{len(obs)} responses matched, need {e.min_percent}% (saw {', '.join(seen)})"


def _invariant(name: str, rep: Mapping[str, Any]) -> tuple[bool, str]:
    records: dict[str, int] = rep["records"]
    if name == "one_record_per_key":
        dup = sorted(k for k, n in records.items() if n > 1)
        return not dup, f"{len(dup)} duplicated keys" + (f" (e.g. {dup[0]})" if dup else "")
    acked = [o["key"] for o in rep["during"] + rep["baseline"] if 200 <= o["status"] < 300]
    lost = [k for k in acked if k not in records]
    return not lost, f"{len(lost)}/{len(acked)} acknowledged records missing"


def assess(c: Contract, rep: Mapping[str, Any]) -> list[tuple[str, bool, str]]:
    """Every assertion for one completed repetition."""
    during = rep["during"]
    out = [("responses", *_share(during, c.during))]
    if len(during) < c.requests:
        out.append(("workload", False, f"only {len(during)}/{c.requests} requests fit in "
                                       f"{c.fault.duration_ms} ms"))  # fmt: skip
    if c.latency:
        lat = c.latency
        v = statistic([o["ms"] for o in during], lat.statistic)
        out.append(("latency", v <= lat.limit_ms,
                    f"{lat.statistic} {v} ms, limit {lat.limit_ms} ms "
                    f"({lat.budget_ms} + {lat.tolerance_percent}%)"))  # fmt: skip
    out += [(i, *_invariant(i, rep)) for i in c.invariants]
    r = rep["recovered_ms"]
    out.append(("recovery", r is not None and r <= c.recovery_ms,
                f"recovered in {r} ms" if r is not None
                else f"no recovery within {c.recovery_ms} ms"))  # fmt: skip
    return out


@dataclass
class Judgement:
    outcome: Outcome
    reason: str
    cases: tuple[CaseResult, ...]
    cleanup_failed: bool = False
    summary: dict[str, str | int | bool] = field(default_factory=dict)


def judge(c: Contract, ev: Mapping[str, Any], path: str) -> Judgement:
    cases: list[CaseResult] = []
    reps = ev["repetitions"]
    done = passed = 0
    stats: list[int] = []
    baseline_bad = ""
    cleanup_bad = False

    def case(name: str, ok: bool | None, detail: str) -> None:
        o = "error" if ok is None else "passed" if ok else "failed"
        cases.append(CaseResult(f"{c.name}::{name}", path, o, detail))

    for i, rep in enumerate(reps, 1):
        if rep["baseline"]:
            ok, why = _share(rep["baseline"], c.baseline)
            if not ok:
                baseline_bad = why
                case(f"r{i}/baseline", None, why)
        if rep.get("complete"):
            res = assess(c, rep)
            done += 1
            passed += all(ok for _, ok, _ in res)
            for name, ok, why in res:
                case(f"r{i}/{name}", ok, why)
            if c.latency:
                stats.append(statistic([o["ms"] for o in rep["during"]], c.latency.statistic))
        if rep.get("cleanup_error"):
            cleanup_bad = True
            case(f"r{i}/cleanup", None, rep["cleanup_error"])

    summary: dict[str, str | int | bool] = {
        "framework": "failspec", "contract": c.name, "repetitions": done, "passed": passed,
        "min_passing": c.min_passing}  # fmt: skip
    if stats:
        summary.update(latency_min_ms=min(stats), latency_max_ms=max(stats),
                       latency_stdev_ms=round(statistics.pstdev(stats)))  # fmt: skip
    tally = f"{passed}/{c.repetitions} repetitions passed, need {c.min_passing}"
    # Once enough repetitions have failed, the verdict cannot change.
    breached = done - passed > c.repetitions - c.min_passing
    if breached:
        first = next(x for x in cases if x.outcome == "failed")
        outcome, why = Outcome.TEST_FAILED, f"{tally}; {first.id}: {first.detail}"
    elif ev.get("error"):
        outcome, why = Outcome(ev["error"]["outcome"]), ev["error"]["message"]
        if outcome not in (Outcome.INFRA_FAILED, Outcome.TIMED_OUT, Outcome.CANCELED):
            raise ValueError("invalid error outcome")
    elif cleanup_bad:
        outcome, why = Outcome.INFRA_FAILED, "fixture cleanup failed; fixture quarantined"
    elif baseline_bad:
        outcome, why = Outcome.UNSUPPORTED, f"baseline not met: {baseline_bad}"
    elif done == c.repetitions and len(reps) == done:
        outcome, why = Outcome.SUCCESS, tally
    else:
        outcome, why = Outcome.UNSUPPORTED, "incomplete experiment evidence"
    return Judgement(outcome, why, tuple(cases), cleanup_bad, summary)


class _Stop(Exception):
    def __init__(self, outcome: Outcome, message: str) -> None:
        super().__init__(message)
        self.outcome = outcome


def run(c: Contract, make: Callable[[], Fixture], quarantine: Quarantine,
        deadline: float, cancel: threading.Event) -> dict[str, Any]:  # fmt: skip
    t0 = time.monotonic()
    ev: dict[str, Any] = {"repetitions": [], "measured": False, "error": None}

    def ms(since: float) -> int:
        return round((time.monotonic() - since) * 1000)

    def check() -> None:
        if cancel.is_set():
            raise _Stop(Outcome.CANCELED, "canceled by request")
        if time.monotonic() > deadline:
            raise _Stop(Outcome.TIMED_OUT, "experiment exceeded the task timeout")

    for n in range(1, c.repetitions + 1):
        fx = make()
        rep: dict[str, Any] = {"fixture": fx.id, "baseline": [], "during": [], "after": [],
                               "records": {}, "recovered_ms": None, "complete": False,
                               "spans": {}}  # fmt: skip
        ev["repetitions"].append(rep)
        seq = 0

        def ask(phase: str, fx: Fixture = fx, n: int = n) -> Obs:
            nonlocal seq
            check()
            seq += 1
            key, start = f"r{n}-{phase}-{seq}", time.monotonic()
            try:
                status, fields = fx.request(c.route, key, c.request_timeout_ms / 1000)
            except (OSError, http.client.HTTPException):
                status, fields = 0, {}
            return {"key": key, "at_ms": ms(t0), "ms": ms(start), "status": status,
                    "fields": fields}  # fmt: skip

        stop = False
        try:
            check()
            fx.start()
            rep["spans"]["setup_done_ms"] = ms(t0)
            for _ in range(c.warmup):
                ask("warmup")
            rep["baseline"] = [ask("baseline") for _ in range(c.baseline_requests)]
            if not _share(rep["baseline"], c.baseline)[0]:
                stop = True
            else:
                ev["measured"] = True
                fx.inject(c.fault)
                began = time.monotonic()
                rep["spans"]["fault_start_ms"] = ms(t0)
                for _ in range(c.requests):
                    if ms(began) >= c.fault.duration_ms:
                        break
                    rep["during"].append(ask("during"))
                    if c.interval_ms:
                        cancel.wait(c.interval_ms / 1000)
                if not fx.active(c.fault):
                    raise ToolError("the fault disappeared during the workload")
                fx.clear()
                rep["spans"]["fault_end_ms"] = ms(t0)
                healed = time.monotonic()
                while ms(healed) <= c.recovery_ms:
                    o = ask("after")
                    rep["after"].append(o)
                    if matches(o, c.baseline):
                        rep["recovered_ms"] = ms(healed)
                        break
                    cancel.wait(0.1)
                if c.invariants:
                    rep["records"] = dict(fx.records())
                rep["complete"] = True
        except _Stop as exc:
            ev["error"] = {"outcome": str(exc.outcome), "message": str(exc)}
        except Exception as exc:
            ev["error"] = {"outcome": str(Outcome.INFRA_FAILED), "message": str(exc)[:500]}
        finally:
            try:
                fx.destroy()
            except Exception as exc:
                rep["cleanup_error"] = f"cleanup failed: {exc}"[:500]
                quarantine.add(fx.id, rep["cleanup_error"])
            rep["spans"]["end_ms"] = ms(t0)
        if stop or ev["error"] or rep.get("cleanup_error"):
            break
    return ev

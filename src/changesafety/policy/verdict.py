"""Pure policy evaluation: plan + outcomes -> verdict. All flags are retained."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from changesafety.executors.contract import CaseResult, Outcome


class Verdict(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"
    ERROR = "ERROR"
    NO_VERDICT = "NO_VERDICT"


EXIT_CODES = {Verdict.PASS: 0, Verdict.NO_VERDICT: 0, Verdict.FAIL: 1,
              Verdict.INCONCLUSIVE: 2, Verdict.ERROR: 3}  # fmt: skip
_RANK = [Verdict.FAIL, Verdict.ERROR, Verdict.INCONCLUSIVE, Verdict.PASS]


@dataclass(frozen=True)
class Evidence:
    outcome: Outcome
    cases: tuple[CaseResult, ...] = ()
    cleanup_failed: bool = False


@dataclass(frozen=True)
class Decision:
    verdict: Verdict
    flags: tuple[dict[str, str], ...]


def _within(path: str, prefix: str) -> bool:
    prefix = prefix.rstrip("/")
    return prefix == "." or path == prefix or path.startswith(prefix + "/")


def covers(cases: tuple[CaseResult, ...], paths: list[str]) -> bool:
    """Every path contributed at least one passing case and no failing one."""
    for p in paths:
        hits = [c for c in cases if _within(c.path, p)]
        if not any(c.outcome == "passed" for c in hits):
            return False
        if any(c.outcome in ("failed", "error") for c in hits):
            return False
    return bool(paths)


def evaluate(plan: Mapping[str, Any], results: Mapping[str, Evidence]) -> Decision:
    flags: list[dict[str, str]] = []
    seen = {Verdict.PASS}

    def flag(level: Verdict | None, code: str, subject: str) -> None:
        if level:
            seen.add(level)
        flags.append({"level": str(level or "INFO"), "code": code, "subject": subject})

    for v in plan["violations"]:
        flag(Verdict.FAIL, "policy_violation", f"{v['id']}: {v['reason']}")
    for b in plan["blockers"]:
        flag(Verdict.INCONCLUSIVE, "blocked", b)
    for g in plan["residual_gaps"]:
        flag(Verdict.INCONCLUSIVE, "residual_gap", f"{g['kind']} {g['path']} {g['detail']}".strip())

    suite: Evidence | None = None
    for t in plan["tasks"]:
        ev = results.get(t["id"])
        if t["role"] == "full_suite":
            suite = ev
        outcome = ev.outcome if ev else None
        if ev and ev.cleanup_failed:
            flag(Verdict.ERROR, "cleanup_failed", t["id"])
        if outcome == Outcome.SUCCESS and t["disposition"] == "runnable":
            continue
        code = f"task_{outcome.lower()}" if outcome else "task_missing_evidence"
        if not t["required"]:
            flag(None, f"optional_{code}", t["id"])
        elif outcome == Outcome.TEST_FAILED:
            flag(Verdict.FAIL, code, t["id"])
        elif outcome in (Outcome.INFRA_FAILED, Outcome.TIMED_OUT):
            flag(Verdict.ERROR, code, t["id"])
        else:
            flag(Verdict.INCONCLUSIVE, code, t["id"])

    for g in plan["fallback_gaps"]:
        ok = suite is not None and suite.outcome == Outcome.SUCCESS and all(
            covers(suite.cases, c["paths"]) for c in g["covered_by"])  # fmt: skip
        if ok:
            flag(None, "covered_by_fallback", g["component"])
        else:
            flag(Verdict.INCONCLUSIVE, "residual_gap", f"component_without_checks {g['component']}")

    if plan["empty_selection"]:
        if plan["no_checks_required"]:
            flag(None, "NO_CHECKS_REQUIRED", plan["no_checks_required"])
        elif not plan["fallback_gaps"]:
            flag(Verdict.INCONCLUSIVE, "empty_plan", "no checks selected")

    return Decision(next(v for v in _RANK if v in seen), tuple(flags))

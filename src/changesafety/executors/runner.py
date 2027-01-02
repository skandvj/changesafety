"""Sequential local execution of a plan."""

import hashlib
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from changesafety import telemetry as tel
from changesafety.analysis.pipeline import Analysis
from changesafety.errors import ChangeSafetyError, InputError
from changesafety.evidence.canonical import digest, to_jsonable
from changesafety.evidence.junit import to_junit
from changesafety.executors import selection, usage
from changesafety.executors.checkout import load_tree, materialize
from changesafety.executors.contract import (
    CaseResult,
    ExecutionResult,
    Outcome,
    TaskSpec,
    TestExecutor,
)
from changesafety.git.adapter import GitRepo, TreeEntry
from changesafety.planning.planner import make_plan
from changesafety.policy.approval import Approval
from changesafety.policy.verdict import Evidence, evaluate
from changesafety.storage.local import LocalStore, write_atomic

RUN_SCHEMA = "changesafety.run/v1"
_NOT_RUN = {"refused": Outcome.REFUSED, "unsupported": Outcome.UNSUPPORTED,
            "missing": Outcome.UNSUPPORTED}  # fmt: skip


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def distrust(
    repo: GitRepo, approval: Approval | None, head: str, attested: str | None
) -> str | None:
    if approval is None:
        return "no approval policy supplied"
    if approval.trust == "attested":
        if attested != head:
            return "head commit was not attested (--trust-head must equal the full commit id)"
        return None
    assert approval.protected_ref
    try:
        tip = repo.resolve_commit(approval.protected_ref)
    except InputError:
        return f"protected ref {approval.protected_ref} not found"
    return None if repo.is_ancestor(head, tip) else f"head is not on {approval.protected_ref}"


def shadow_comparison(
    plan: dict[str, Any], results: Mapping[str, ExecutionResult]
) -> dict[str, Any] | None:
    suite = next((t for t in plan["tasks"] if t["role"] == "full_suite"), None)
    if suite is None:
        return None
    full = results[suite["id"]]
    selected = [t for t in plan["tasks"] if t["role"] == "selected"]
    ran = {c.id for t in selected for c in results[t["id"]].cases}
    failed = sorted(c.id for c in full.cases if c.outcome in ("failed", "error"))
    complete = full.outcome in (Outcome.SUCCESS, Outcome.TEST_FAILED) and bool(full.cases)
    return {
        "comparable": complete,
        "selected_checks": len(selected),
        "total_checks": plan["total_checks"],
        "full_suite_outcome": str(full.outcome),
        "full_suite_cases": len(full.cases),
        "selected_cases": len(ran),
        "full_suite_failures": failed,
        # Failures the selection would have missed in this run.
        "missed_failures": [f for f in failed if f not in ran],
        "selected_checks_passing": sum(
            results[t["id"]].outcome == Outcome.SUCCESS for t in selected
        ),
    }


LIMITATIONS = [
    "Executed as a trusted local subprocess; this is not a sandbox.",
    "Passing checks do not prove the absence of regressions.",
    "One run's shadow comparison cannot justify skipping the full suite.",
    "Selected test selection can skip a failing test. Shadow mode is the default.",
]


def revalidate(
    repo_path: Path, stored: dict[str, Any], approval: Approval | None,
    executors: Mapping[str, TestExecutor],
) -> tuple[dict[str, Any], Analysis]:  # fmt: skip
    """Rebuild a plan, which revalidates approval, analyzer, and executor versions."""
    i = stored["inputs"]
    plan, analysis = make_plan(
        repo_path, i["base"], i["head"], approval, executors,
        compare=i["compare"], manifest_path=i["manifest_path"],
        worktree_parent=i.get("worktree_parent"),
    )  # fmt: skip
    if plan["plan_id"] != stored["plan_id"]:
        raise InputError("plan is stale: approval policy or analyzer changed; create a new plan")
    return plan, analysis


def not_runnable(t: Mapping[str, Any]) -> ExecutionResult | None:
    if t["disposition"] == "runnable":
        return None
    return ExecutionResult(_NOT_RUN[t["disposition"]], t["detail"])


def execute_task(
    t: Mapping[str, Any], executors: Mapping[str, TestExecutor], tree: Mapping[str, TreeEntry],
    blobs: Mapping[str, bytes], out: Path, record_usage: bool = False,
    record_selector: bool = False, only: tuple[str, ...] | None = None,
) -> ExecutionResult:  # fmt: skip
    out.mkdir(parents=True)
    args = only if only is not None else tuple(t["args"])
    spec = TaskSpec(t["id"], t["executor"], t["executor_version"], args,
                    t["timeout_seconds"], t["environment"], tuple(t["allowed_skips"]),
                    tuple(t.get("source_roots", ())), record_usage, record_selector)  # fmt: skip
    with tempfile.TemporaryDirectory(prefix="cs-work-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp).resolve()
        try:
            with tel.span("checkout", files=len(tree)):
                materialize(tree, blobs, work)
            with tel.span("execute", executor=t["executor"]) as sp, \
                    tel.timed("execution.duration", executor=t["executor"]):  # fmt: skip
                res = executors[t["executor"]].execute(spec, work, out)
                sp.set(outcome=str(res.outcome), cases=len(res.cases))
                return res
        except Exception as exc:
            return ExecutionResult(Outcome.INFRA_FAILED, f"{type(exc).__name__}: {exc}")


def task_record(
    t: Mapping[str, Any], res: ExecutionResult, run_id: str, head: str, n: int, attempt: int,
    started: str, clock: float, run_dir: Path, rel: str,
) -> dict[str, Any]:  # fmt: skip
    artifacts = []
    for name in res.files:
        data = (run_dir / rel / name).read_bytes()
        artifacts.append({"path": f"{rel}/{name}", "bytes": len(data),
                          "digest": "sha256:" + hashlib.sha256(data).hexdigest()})  # fmt: skip
    counts: dict[str, int] = {}
    for c in res.cases:
        counts[c.outcome] = counts.get(c.outcome, 0) + 1
    return {
        "task_id": t["id"], "role": t["role"], "required": t["required"], "revision": head,
        "executor": t["executor"], "executor_version": t["executor_version"],
        "attempt_id": f"{run_id}/{n}/{attempt}" if attempt else None,
        "attempt": attempt,
        "started_at": started, "finished_at": now(),
        "duration_ms": round((time.monotonic() - clock) * 1000),
        "outcome": str(res.outcome), "reason": res.reason, "exit_code": res.exit_code,
        "coverage": {"collected": res.collected, "counts": counts},
        "cases": to_jsonable(res.cases),
        "artifacts": artifacts,
        "environment": dict(res.environment),
        "environment_digest": digest(dict(res.environment)) if res.environment else None,
        "framework": dict(res.framework),
        **({"final": True} if res.final else {}),
        **({"cleanup_failed": True} if res.cleanup_failed else {}),
    }  # fmt: skip


def result_from_record(rec: Mapping[str, Any]) -> ExecutionResult:
    return ExecutionResult(
        Outcome(rec["outcome"]), rec["reason"], rec["exit_code"],
        tuple(CaseResult(**c) for c in rec["cases"]), rec["coverage"]["collected"],
        final=rec.get("final", False), cleanup_failed=rec.get("cleanup_failed", False),
    )  # fmt: skip


def summarize(
    plan: dict[str, Any], results: Mapping[str, ExecutionResult], records: list[dict[str, Any]]
) -> dict[str, Any]:
    with tel.span("policy.evaluate") as sp:
        decision = evaluate(
            plan, {k: Evidence(v.outcome, v.cases, v.cleanup_failed) for k, v in results.items()}
        )
        sp.set(verdict=str(decision.verdict), flags=len(decision.flags))
    return {
        "state": "FINISHED",
        "verdict": str(decision.verdict),
        "flags": list(decision.flags),
        "environments": sorted(
            {t["environment_digest"] for t in records if t["environment_digest"]}
        ),
        "shadow": shadow_comparison(plan, results),
        "limitations": list(LIMITATIONS),
    }


def verify(
    repo_path: Path, plan_id: str, approval: Approval | None, store: LocalStore,
    executors: Mapping[str, TestExecutor], *, trust_head: str | None = None,
    record_usage: bool = False, select_tests: bool = True,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:  # fmt: skip
    run_id = f"run-{uuid.uuid4().hex}"
    if not tel.observing():
        return _verify(
            run_id,
            repo_path,
            plan_id,
            approval,
            store,
            executors,
            trust_head,
            record_usage,
            select_tests,
            progress,
        )
    ctx, t0 = tel.run_context(run_id), time.monotonic()
    error, verdict = "", ""
    try:
        with tel.adopt(ctx, run_id=run_id):
            run = _verify(
                run_id,
                repo_path,
                plan_id,
                approval,
                store,
                executors,
                trust_head,
                record_usage,
                select_tests,
                progress,
            )
            verdict = run["verdict"]
            tel.event("run_finished", verdict=verdict)
    except Exception as exc:
        error = tel.error_kind(exc)
        raise
    finally:
        took = time.monotonic() - t0
        tel.past_span("run", None, took, fixed=ctx, error=error or ("ERROR" if verdict == "ERROR"
                      else ""), run_id=run_id, verdict=verdict)  # fmt: skip
    state = {"PASS": "PASSED", "FAIL": "FAILED"}.get(verdict, verdict)  # same as the coordinator
    tel.record("runs", state=state)
    tel.record("run.duration", took, state=state)
    tel.coverage_gaps(run["flags"])
    for t in run["tasks"]:
        if t["attempt"]:
            tel.record("attempts", outcome=t["outcome"], executor=t["executor"])
            if t["executor"] == "failspec":
                tel.fault_assertions(t["cases"])
    return run


def _note(progress: Callable[[str], None] | None, message: str) -> None:
    if progress is not None:
        progress(message)


def _within(path: str, prefix: str) -> bool:
    prefix = prefix.rstrip("/")
    return prefix in ("", ".") or path == prefix or path.startswith(prefix + "/")


def _covered_paths(
    task: Mapping[str, Any], suite: Mapping[str, Any], executors: Mapping[str, TestExecutor]
) -> bool:
    if task["executor"] != suite["executor"]:
        return False
    if dict(task["environment"]) != dict(suite["environment"]):
        return False
    spec = executors.get(task["executor"])
    if spec is None:
        return False
    suite_paths = spec.implicit_inputs(tuple(suite["args"]))
    check_paths = spec.implicit_inputs(tuple(task["args"]))
    return bool(check_paths) and all(
        any(_within(path, root) for root in suite_paths) for path in check_paths
    )


def result_from_suite(
    task: Mapping[str, Any],
    suite: Mapping[str, Any],
    suite_res: ExecutionResult,
    executors: Mapping[str, TestExecutor],
) -> ExecutionResult:
    """Build a named-check result from the full-suite cases that belong to it."""
    if suite_res.outcome not in (Outcome.SUCCESS, Outcome.TEST_FAILED):
        return ExecutionResult(suite_res.outcome, suite_res.reason, suite_res.exit_code)
    spec = executors[task["executor"]]
    paths = spec.implicit_inputs(tuple(task["args"]))
    cases = tuple(
        case for case in suite_res.cases if any(_within(case.path, path) for path in paths)
    )
    if not cases:
        return ExecutionResult(Outcome.UNSUPPORTED, "full suite left no cases for this check")
    if any(case.outcome in ("failed", "error") for case in cases):
        return ExecutionResult(Outcome.TEST_FAILED, "tests failed", 1, cases, len(cases))
    allowed = set(task["allowed_skips"])
    blocked = [case for case in cases if case.outcome != "passed" and case.id not in allowed]
    if blocked:
        return ExecutionResult(
            Outcome.UNSUPPORTED,
            f"{len(blocked)} tests not run to a pass ({blocked[0].outcome})",
            0,
            cases,
            len(cases),
        )
    if not any(case.outcome == "passed" for case in cases):
        if all(case.id in allowed for case in cases):
            return ExecutionResult(
                Outcome.SUCCESS, "read from the full suite", 0, cases, len(cases)
            )
        return ExecutionResult(Outcome.UNSUPPORTED, "no test passed", 0, cases, len(cases))
    return ExecutionResult(Outcome.SUCCESS, "read from the full suite", 0, cases, len(cases))


def _execute_with_progress(
    task: Mapping[str, Any], executors: Mapping[str, TestExecutor], tree: Mapping[str, TreeEntry],
    blobs: Mapping[str, bytes], out: Path, record_usage: bool, record_selector: bool,
    only: tuple[str, ...] | None, progress: Callable[[str], None] | None,
) -> ExecutionResult:  # fmt: skip
    _note(progress, f"Running {task['id']}")
    started = time.monotonic()
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(15):
            elapsed = int(time.monotonic() - started)
            _note(progress, f"Still running {task['id']} ({elapsed}s)")

    ticker = threading.Thread(target=beat, daemon=True)
    if progress is not None:
        ticker.start()
    try:
        return execute_task(task, executors, tree, blobs, out, record_usage, record_selector, only)
    finally:
        stop.set()


def _verify(
    run_id: str, repo_path: Path, plan_id: str, approval: Approval | None, store: LocalStore,
    executors: Mapping[str, TestExecutor], trust_head: str | None, record_usage: bool,
    select_tests: bool, progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:  # fmt: skip
    plan, analysis = revalidate(repo_path, store.get_plan(plan_id), approval, executors)
    suite = next((t for t in plan["tasks"] if t["role"] == "full_suite"), None)
    if record_usage and (plan["mode"] != "shadow" or suite is None):
        raise InputError("recording usage needs shadow mode and a full suite")
    sel_mode = approval.test_selection if approval is not None else "shadow"
    pytest_suite = suite is not None and suite["executor"] == "pytest"
    want_sel = bool(select_tests and pytest_suite and approval is not None)
    if record_usage and sel_mode == "selected":
        raise InputError("recording usage needs the full suite; set test_selection: shadow")

    head = plan["inputs"]["head"]
    repo = GitRepo(repo_path)
    refusal = distrust(repo, approval, head, trust_head)
    run_dir = store.run_dir(run_id)
    run_dir.mkdir(parents=True)
    run: dict[str, Any] = {
        "schema": RUN_SCHEMA, "kind": "run", "run_id": run_id, "plan_id": plan["plan_id"],
        "state": "RUNNING", "mode": plan["mode"], "base": plan["effective_base"], "head": head,
        "started_at": now(), "tasks": [],
    }  # fmt: skip
    store.put_run(run)
    t0 = time.monotonic()

    blobs: dict[str, bytes] = {}
    setup_error = None
    if refusal is None and any(t["disposition"] == "runnable" for t in plan["tasks"]):
        try:
            blobs = load_tree(repo, analysis.head.tree)
        except InputError as exc:
            refusal = str(exc)
        except ChangeSafetyError as exc:
            setup_error = str(exc)

    prediction: dict[str, Any] | None = None
    only: tuple[str, ...] | None = None
    ran = "all"
    if want_sel and refusal is None and setup_error is None and suite is not None:
        try:
            prediction = selection.predict(store, repo, analysis, suite)
        except Exception as exc:
            prediction = {
                "schema": selection.SCHEMA,
                "status": "unavailable",
                "detail": f"{type(exc).__name__}: {exc}"[:300],
            }
        if sel_mode == "selected" and prediction.get("status") == "compared":
            chosen = selection.targets(prediction)
            spec = executors.get("pytest")
            env = suite["environment"]
            if chosen and spec is not None and spec.validate(chosen, env) is None:
                only = chosen
                ran = "selected"
        if prediction and prediction.get("status") == "compared":
            _note(progress, "Using the earlier recording to choose tests")
        elif want_sel:
            _note(progress, "No earlier recording yet; this run will save one")

    reuse = (
        plan["mode"] == "shadow"
        and suite is not None
        and suite["disposition"] == "runnable"
        and getattr(executors.get(suite["executor"]), "reuse_covered_checks", False)
    )
    covered = {
        t["id"]
        for t in plan["tasks"]
        if reuse
        and suite is not None
        and t["role"] == "selected"
        and _covered_paths(t, suite, executors)
    }

    results: dict[str, ExecutionResult] = {}
    attempted_ids: set[str] = set()
    clocks: dict[str, tuple[str, float]] = {}

    def run_one(n: int, t: Mapping[str, Any]) -> None:
        started, clock = now(), time.monotonic()
        clocks[t["id"]] = (started, clock)
        rel = f"tasks/{n:04d}"
        failed_pre = [
            p for p in t["depends_on"] if results.get(p) and results[p].outcome != Outcome.SUCCESS
        ]
        attempted = False
        if t["disposition"] != "runnable":
            res = ExecutionResult(_NOT_RUN[t["disposition"]], t["detail"])
        elif refusal:
            res = ExecutionResult(Outcome.REFUSED, refusal)
        elif setup_error:
            res = ExecutionResult(Outcome.INFRA_FAILED, setup_error)
        elif failed_pre:
            res = ExecutionResult(Outcome.SKIPPED, f"prerequisite did not succeed: {failed_pre[0]}")
        else:
            attempted = True
            with tel.span("attempt", run_id=run_id, task_id=t["id"], attempt=1,
                          executor=t["executor"]) as sp:  # fmt: skip
                res = _execute_with_progress(
                    t,
                    executors,
                    analysis.head.tree,
                    blobs,
                    run_dir / rel,
                    record_usage and t is suite,
                    want_sel and t is suite and only is None,
                    only if t is suite else None,
                    progress,
                )
                sp.set(outcome=str(res.outcome))
                if res.outcome in (Outcome.INFRA_FAILED, Outcome.TIMED_OUT):
                    sp.fail(str(res.outcome))
            _note(progress, f"{res.outcome} {t['id']}")
        if attempted:
            attempted_ids.add(t["id"])
        results[t["id"]] = res

    indexed = list(enumerate(plan["tasks"]))
    if covered and suite is not None:
        for n, t in indexed:
            if t["id"] not in covered:
                run_one(n, t)
        suite_res = results[suite["id"]]
        for t in (task for _, task in indexed):
            if t["id"] not in covered:
                continue
            started, clock = now(), time.monotonic()
            clocks[t["id"]] = (started, clock)
            if t["disposition"] != "runnable":
                res = ExecutionResult(_NOT_RUN[t["disposition"]], t["detail"])
            elif refusal:
                res = ExecutionResult(Outcome.REFUSED, refusal)
            elif setup_error:
                res = ExecutionResult(Outcome.INFRA_FAILED, setup_error)
            else:
                res = result_from_suite(t, suite, suite_res, executors)
                _note(progress, f"{res.outcome} {t['id']} from the full suite")
            results[t["id"]] = res
    else:
        for n, t in indexed:
            run_one(n, t)

    for n, t in indexed:
        started, clock = clocks[t["id"]]
        run["tasks"].append(
            task_record(
                t,
                results[t["id"]],
                run_id,
                head,
                n,
                1 if t["id"] in attempted_ids else 0,
                started,
                clock,
                run_dir,
                f"tasks/{n:04d}",
            )
        )
        store.put_run(run)

    run.update(summarize(plan, results, run["tasks"]), finished_at=now(),
               duration_ms=round((time.monotonic() - t0) * 1000))  # fmt: skip
    if record_usage and suite is not None and approval is not None:
        rec = next(r for r in run["tasks"] if r["task_id"] == suite["id"])
        try:
            run["usage"] = usage.report(store, repo, analysis, approval, suite, rec,
                                        results[suite["id"]], run_id,
                                        plan["inputs"]["manifest_path"])  # fmt: skip
        except Exception as exc:  # advisory output must never fail a run
            run["usage"] = {"advisory": True, "recorded": False, "status": "unavailable",
                            "detail": f"{type(exc).__name__}: {exc}"[:300]}  # fmt: skip
    if want_sel and suite is not None:
        rec = next(r for r in run["tasks"] if r["task_id"] == suite["id"])
        try:
            run["selection"] = selection.report(
                store,
                repo,
                analysis,
                suite,
                rec,
                results[suite["id"]],
                run_id,
                sel_mode,
                prediction,
                ran,
                persist=analysis.report["comparison"].get("source") != "worktree",
            )
        except Exception as exc:
            run["selection"] = {
                "schema": selection.SCHEMA,
                "mode": sel_mode,
                "ran": ran,
                "recorded": False,
                "status": "unavailable",
                "detail": f"{type(exc).__name__}: {exc}"[:300],
            }
        if ran == "selected" and isinstance(run.get("shadow"), dict):
            run["shadow"] = {
                **run["shadow"],
                "comparable": False,
                "missed_failures": [],
                "detail": "test selection ran a subset of the full suite",
            }
    write_atomic(run_dir / "junit.xml", to_junit(run))
    store.put_run(run)
    return run

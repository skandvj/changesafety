"""Submission logic and the local worker loop for one configured repository."""

import hashlib
import logging
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg

from changesafety import telemetry as tel
from changesafety.errors import ChangeSafetyError, ConfigError, InputError
from changesafety.evidence.canonical import digest
from changesafety.executors.checkout import load_tree
from changesafety.executors.contract import ExecutionResult, Outcome, TestExecutor
from changesafety.executors.process import cancel_on
from changesafety.executors.runner import (
    distrust,
    execute_task,
    not_runnable,
    now,
    revalidate,
    task_record,
)
from changesafety.git.adapter import GitRepo, TreeEntry
from changesafety.planning.planner import make_plan
from changesafety.policy.approval import Approval, ensure_outside, load_approval
from changesafety.storage.postgres import Conflict, Lease, PgStore

log = logging.getLogger("changesafety")


@dataclass(frozen=True)
class Config:
    repo: Path
    approval: Path
    state_dir: Path

    def __post_init__(self) -> None:
        ensure_outside(self.approval, self.repo, "approval policy")
        ensure_outside(self.state_dir, self.repo, "state directory")
        GitRepo(self.repo)

    def load(self) -> Approval:
        return load_approval(self.approval, self.repo)  # reread so revocation applies


def invalid_artifact(rec: dict[str, Any], what: str) -> dict[str, Any]:
    return {**rec, "outcome": str(Outcome.INFRA_FAILED), "artifacts": [],
            "reason": f"artifact invalid: {what}"}  # fmt: skip


class Coordinator:
    def __init__(self, cfg: Config, store: PgStore, executors: Mapping[str, TestExecutor]) -> None:
        self.cfg, self.store, self.executors = cfg, store, executors

    def create_plan(self, base: str, head: str, compare: str = "direct") -> dict[str, Any]:
        with tel.span("plan.create"):
            return self._create_plan(base, head, compare)

    def _create_plan(self, base: str, head: str, compare: str) -> dict[str, Any]:
        plan, _ = make_plan(self.cfg.repo, base, head, self.cfg.load(), self.executors,
                            compare=compare)  # fmt: skip
        self.store.put_plan(plan)
        return plan

    def submit(self, plan_id: str, key: str, trust_head: str | None) -> str:
        with tel.span("run.submit", root=tel.current() is None) as sp:
            run = self._submit(plan_id, key, trust_head)
            sp.set(run_id=run)
            sp.link(tel.run_context(run))
            return run

    def _submit(self, plan_id: str, key: str, trust_head: str | None) -> str:
        request = digest({"plan_id": plan_id, "trust_head": trust_head})
        if existing := self.store.find_submission(key, request):
            return existing
        approval = self.cfg.load()
        stored = self.store.get_plan(plan_id)
        try:
            plan, analysis = revalidate(self.cfg.repo, stored, approval, self.executors)
        except InputError as exc:
            raise Conflict(str(exc)) from None
        repo = GitRepo(self.cfg.repo)
        refusal = distrust(repo, approval, plan["inputs"]["head"], trust_head)
        if refusal is None:
            try:
                load_tree(repo, analysis.head.tree)
            except InputError as exc:
                refusal = str(exc)
        preset = {}
        for t in plan["tasks"]:
            r = not_runnable(t) or (ExecutionResult(Outcome.REFUSED, refusal) if refusal else None)
            if r:
                preset[t["id"]] = r
        return self.store.create_run(plan, key, request, preset)

    def complete(self, lease: Lease, rec: dict[str, Any]) -> str:
        """Accept a result only if its artifacts exist and match their digests."""
        with tel.span("artifacts.verify", count=len(rec["artifacts"])) as sp:
            checked = self._checked(lease, rec)
            if checked is not rec:
                sp.fail("invalid_artifact")
            rec = checked
        return self.store.complete(lease, rec)

    def _checked(self, lease: Lease, rec: dict[str, Any]) -> dict[str, Any]:
        root = (self.cfg.state_dir / "runs" / lease.run_id).resolve()
        prefix = f"tasks/{lease.position:04d}/{lease.attempt}/"
        for a in rec["artifacts"]:
            path = (root / a["path"]).resolve()
            ok = (
                a["path"].startswith(prefix)
                and root in path.parents
                and path.is_file()
                and "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest() == a["digest"]
            )
            if not ok:
                return invalid_artifact(rec, a["path"])
        return rec

    def refusal(self, plan: dict[str, Any], task: dict[str, Any]) -> ExecutionResult | None:
        """Why a leased task must not run now, if anything."""
        try:
            if self.cfg.load().digest != plan["approval"]["digest"]:
                return ExecutionResult(Outcome.REFUSED, "approval policy changed after submission")
        except ConfigError as exc:
            return ExecutionResult(Outcome.REFUSED, str(exc))
        ex = self.executors.get(task["executor"])
        if ex is None or ex.version != task["executor_version"]:
            return ExecutionResult(Outcome.UNSUPPORTED, "executor version unavailable")
        return None

    def source(self, revision: str) -> tuple[dict[str, TreeEntry], dict[str, bytes]]:
        repo = GitRepo(self.cfg.repo)
        tree = repo.list_tree(revision)
        return tree, load_tree(repo, tree)


class Worker:
    def __init__(self, coord: Coordinator, worker_id: str | None = None) -> None:
        self.coord = coord
        self.id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"

    def _execute(
        self, lease: Lease, task: dict[str, Any], plan: dict[str, Any], out: Path
    ) -> ExecutionResult:
        try:
            if refused := self.coord.refusal(plan, task):
                return refused
            with tel.span("source.load"):
                tree, blobs = self.coord.source(plan["inputs"]["head"])
            return execute_task(task, self.coord.executors, tree, blobs, out)
        except ChangeSafetyError as exc:
            return ExecutionResult(Outcome.INFRA_FAILED, str(exc))

    def run_once(self) -> bool:
        store = self.coord.store
        store.reap()
        lease = store.claim(self.id)
        if lease is None:
            return False
        with tel.adopt(tel.attempt_context(lease.run_id, lease.position, lease.attempt),
                       run_id=lease.run_id, task_id=lease.task_id, attempt=lease.attempt,
                       worker_id=self.id), tel.span("worker.attempt"):  # fmt: skip
            return self._work(lease)

    def _work(self, lease: Lease) -> bool:
        store = self.coord.store
        plan = store.plan_for_run(lease.run_id)
        task = plan["tasks"][lease.position]
        run_dir = self.coord.cfg.state_dir / "runs" / lease.run_id
        rel = f"tasks/{lease.position:04d}/{lease.attempt}"
        started, clock = now(), time.monotonic()

        status = store.heartbeat(lease)
        if status == "lost":
            return True
        stop, done, lost = threading.Event(), threading.Event(), threading.Event()
        interval = store.settings.lease_seconds / 3

        def beat() -> None:
            last = time.monotonic()
            while not done.wait(interval):
                try:
                    s = store.heartbeat(lease)
                except psycopg.Error:
                    s = "lost" if time.monotonic() - last > store.settings.lease_seconds else "ok"
                    if s == "ok":
                        continue
                last = time.monotonic()
                if s != "ok":
                    if s == "lost":
                        lost.set()
                    stop.set()
                    return

        if status == "cancel":
            res = ExecutionResult(Outcome.CANCELED, "run canceled")
        else:
            th = threading.Thread(target=beat, daemon=True)
            th.start()
            try:
                with cancel_on(stop):
                    res = self._execute(lease, task, plan, run_dir / rel)
            finally:
                done.set()
                th.join()
        if lost.is_set():
            log.warning("lease lost for %s/%s; discarding result", lease.run_id, lease.task_id)
            return True
        rec = task_record(task, res, lease.run_id, plan["inputs"]["head"], lease.position,
                          lease.attempt, started, clock, run_dir, rel)  # fmt: skip
        for i in range(5):  # safe to resend: completion is idempotent
            try:
                self.coord.complete(lease, rec)
                break
            except psycopg.OperationalError:
                if i == 4:
                    raise
                time.sleep(0.2 * 2**i)
        return True

    def run_forever(self, stop: threading.Event, poll: float = 0.5) -> None:
        while not stop.is_set():
            try:
                if self.run_once():
                    continue
            except psycopg.OperationalError as exc:
                log.warning("database unavailable: %s", exc)
            stop.wait(poll)

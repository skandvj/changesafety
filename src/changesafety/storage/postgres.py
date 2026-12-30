"""Durable run state in PostgreSQL. Every transition is one short transaction.

Lock ordering: operations that change more than one task lock the run row
first (FOR NO KEY UPDATE), then task rows. Claiming and heartbeats lock a
single task row and never wait for a run lock, so the two cannot deadlock.
"""

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Json
from psycopg_pool import ConnectionPool

from changesafety import telemetry as tel
from changesafety.errors import InputError, ToolError
from changesafety.evidence.canonical import digest
from changesafety.executors.contract import ExecutionResult, Outcome
from changesafety.executors.runner import (
    RUN_SCHEMA,
    now,
    result_from_record,
    summarize,
    task_record,
)

ACTIVE = ("BLOCKED", "READY", "LEASED", "RUNNING", "RETRY_WAIT")
_RUN_STATE = {"PASS": "PASSED", "FAIL": "FAILED", "INCONCLUSIVE": "INCONCLUSIVE", "ERROR": "ERROR"}

CLAIM_SQL = """
SELECT run_id, task_id, position, attempts, fencing_token FROM tasks
WHERE state = 'READY' ORDER BY ready_at, run_id, position
LIMIT 1 FOR UPDATE SKIP LOCKED"""
CLAIM_CAPABLE_SQL = """
SELECT run_id, task_id, position, attempts, fencing_token FROM tasks
WHERE state = 'READY' AND requires <@ %s::text[] ORDER BY ready_at, run_id, position
LIMIT 1 FOR UPDATE SKIP LOCKED"""
CLAIM_HINTED_SQL = """
SELECT run_id, task_id, position, attempts, fencing_token FROM tasks
WHERE run_id = %s AND task_id = %s AND state = 'READY' AND requires <@ %s::text[]
FOR UPDATE SKIP LOCKED"""
EXPIRED_SQL = """
SELECT DISTINCT run_id FROM tasks
WHERE state IN ('LEASED', 'RUNNING') AND lease_until <= clock_timestamp() LIMIT 100"""

type Conn = psycopg.Connection[dict[str, Any]]


_AGE = "extract(epoch FROM clock_timestamp() - {})::float8"


def _attempt_ended(run: str, task: str, n: int, attempt: int, worker: str, executor: str,
                   outcome: str, seconds: float) -> None:  # fmt: skip
    tel.record("attempts", outcome=outcome, executor=executor)
    prev = [tel.attempt_context(run, n, attempt - 1)] if attempt > 1 else []
    bad = outcome if outcome in ("INFRA_FAILED", "TIMED_OUT", "EXPIRED") else ""
    tel.past_span("attempt", tel.run_context(run), seconds, links=prev, error=bad,
                  fixed=tel.attempt_context(run, n, attempt), run_id=run, task_id=task,
                  attempt=attempt, worker_id=worker, executor=executor,
                  outcome=outcome)  # fmt: skip
    with tel.adopt(tel.attempt_context(run, n, attempt)):
        tel.event("attempt_finished", run_id=run, task_id=task, attempt=attempt,
                  worker_id=worker, outcome=outcome)  # fmt: skip


class Conflict(InputError):
    kind = "conflict"


class NotFound(InputError):
    kind = "not_found"


@dataclass(frozen=True)
class Settings:
    lease_seconds: float = 30.0
    max_attempts: int = 3
    backoff_seconds: float = 1.0


@dataclass(frozen=True)
class Lease:
    run_id: str
    task_id: str
    position: int
    attempt: int
    token: int
    worker: str


@dataclass(frozen=True)
class WorkerInfo:
    id: str
    secret_hash: str
    draining: bool


def requirements(task: dict[str, Any]) -> list[str]:
    """Labels a remote worker needs. Must match the backfill in migration 002."""
    env = [f"env:{k}={v}" for k, v in sorted(task["environment"].items())]
    return [f"executor:{task['executor']}@{task['executor_version']}", *env]


connections = 0  # approximate count, for measurements


def connect(dsn: str) -> Conn:
    global connections
    connections += 1
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=5)


def migrate(dsn: str) -> list[str]:
    """Apply pending migrations once, serialized by an advisory lock."""
    applied = []
    files = sorted(
        (f for f in resources.files("changesafety.storage").joinpath("migrations").iterdir()
         if f.name.endswith(".sql")), key=lambda f: f.name)  # fmt: skip
    with connect(dsn) as c, c.transaction():
        c.execute("SELECT pg_advisory_xact_lock(727001)")
        c.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations "
            "(name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["name"] for r in c.execute("SELECT name FROM schema_migrations")}
        for f in files:
            if f.name not in done:
                c.execute(f.read_text().encode())
                c.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                applied.append(f.name)
    return applied


def _one(c: Conn, sql: str, *args: Any) -> dict[str, Any] | None:
    return c.execute(sql.encode(), args).fetchone()


def _all(c: Conn, sql: str, *args: Any) -> list[dict[str, Any]]:
    return c.execute(sql.encode(), args).fetchall()


def _exec(c: Conn, sql: str, *args: Any) -> int:
    return c.execute(sql.encode(), args).rowcount


def _audit(c: Conn, run: str, task: str | None, actor: str, event: str, detail: str = "") -> None:
    _exec(
        c,
        "INSERT INTO audit_events (run_id, task_id, actor, event, detail) "
        "VALUES (%s, %s, %s, %s, %s)",
        run,
        task,
        actor,
        event,
        detail.replace("\0", "?"),
    )


def _synthetic(
    plan: dict[str, Any], run: str, n: int, outcome: Outcome, why: str
) -> dict[str, Any]:
    return task_record(
        plan["tasks"][n],
        ExecutionResult(outcome, why),
        run,
        plan["inputs"]["head"],
        n,
        0,
        now(),
        time.monotonic(),
        Path(),
        "",
    )


class PgStore:
    def __init__(self, dsn: str, settings: Settings = Settings(),
                 failpoint: Callable[[str], None] = lambda _: None, *,
                 pool_size: int = 0, pool_timeout: float = 5.0) -> None:  # fmt: skip
        self.dsn, self.settings, self.failpoint = dsn, settings, failpoint
        self._pool: ConnectionPool[Conn] | None = None
        if pool_size:
            self._pool = ConnectionPool(
                dsn, connection_class=psycopg.Connection[dict[str, Any]],
                kwargs={"autocommit": True, "row_factory": dict_row, "connect_timeout": 5},
                min_size=1, max_size=pool_size, timeout=pool_timeout, max_idle=60,
                check=ConnectionPool.check_connection, open=True, name="changesafety")  # fmt: skip
        self._changed = threading.Condition()
        self.generation = 0  # bumped when this process makes work available
        self.outbox = False  # record a hint whenever a task becomes READY
        self.ready = threading.Event()  # set after such a hint commits
        self._local = threading.local()

    @contextmanager
    def conn(self) -> Iterator[Conn]:
        """Borrow a connection. Never nest these: a full pool would deadlock."""
        if self._pool is None:
            with connect(self.dsn) as c:
                yield c
        else:
            with self._pool.connection() as c:  # PoolTimeout is an OperationalError
                yield c

    def pool_stats(self) -> dict[str, int]:
        if self._pool is None:
            return {}
        st = self._pool.get_stats()
        keys = ("pool_size", "pool_max", "pool_available", "requests_waiting",
                "requests_num", "requests_errors", "connections_num")  # fmt: skip
        return {k: st.get(k, 0) for k in keys}

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()

    def wake(self) -> None:
        with self._changed:
            self.generation += 1
            self._changed.notify_all()

    def wait_for_change(self, seen: int, timeout: float) -> None:
        with self._changed:
            self._changed.wait_for(lambda: self.generation != seen, timeout)

    @contextmanager
    def tx(self, name: str = "") -> Iterator[Conn]:
        with self.conn() as c:
            with c.transaction():
                self._local.hinted = False
                self._local.later = []
                yield c
                self.failpoint(f"{name}:before_commit")
            later, self._local.later = self._local.later, []
            if self._local.hinted:
                self.ready.set()
                self.wake()
            self.failpoint(f"{name}:after_commit")
        for emit in later:  # only committed transitions are observed
            tel.guard(emit)

    def _later(self, emit: Callable[..., None], *args: Any, **kw: Any) -> None:
        self._local.later.append(partial(emit, *args, **kw))

    # -- plans and runs ---------------------------------------------------

    def put_plan(self, plan: dict[str, Any]) -> None:
        with self.tx() as c:
            _exec(c, "INSERT INTO plans (plan_id, body) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                  plan["plan_id"], Json(plan))  # fmt: skip

    def _plan(self, c: Conn, plan_id: str) -> dict[str, Any]:
        row = _one(c, "SELECT body FROM plans WHERE plan_id = %s", plan_id)
        if row is None:
            raise NotFound("unknown plan")
        body: dict[str, Any] = row["body"]
        if digest({k: v for k, v in body.items() if k != "plan_id"}) != plan_id:
            raise ToolError("stored plan does not match its id")
        return body

    def get_plan(self, plan_id: str) -> dict[str, Any]:
        with self.conn() as c:
            return self._plan(c, plan_id)

    def find_submission(self, key: str, request: str) -> str | None:
        with self.conn() as c:
            return self._existing(c, key, request)

    @staticmethod
    def _existing(c: Conn, key: str, request: str) -> str | None:
        row = _one(c, "SELECT run_id, request_digest FROM runs WHERE submission_key = %s", key)
        if row is None:
            return None
        if row["request_digest"] != request:
            raise Conflict("idempotency key was already used for a different request")
        return str(row["run_id"])

    def create_run(self, plan: dict[str, Any], key: str, request: str,
                   preset: dict[str, ExecutionResult]) -> str:  # fmt: skip
        """Create a run once per key. `preset` holds results for tasks that will not run."""
        run = f"run-{uuid.uuid4().hex}"
        with self.tx("create_run") as c:
            if not _exec(c, "INSERT INTO runs (run_id, plan_id, submission_key, request_digest, "
                            "trace_link) VALUES (%s, %s, %s, %s, %s) "
                            "ON CONFLICT (submission_key) DO NOTHING",
                         run, plan["plan_id"], key, request,
                         tel.current_header() or None):  # fmt: skip
                existing = self._existing(c, key, request)
                assert existing
                return existing
            _audit(c, run, None, "api", "run_created")
            if tel.observing():
                self._later(self._created, run, plan)
            for n, t in enumerate(plan["tasks"]):
                _exec(c, "INSERT INTO tasks (run_id, task_id, position, state, max_attempts, "
                         "requires) VALUES (%s, %s, %s, 'BLOCKED', %s, %s)",
                      run, t["id"], n, self.settings.max_attempts, requirements(t))  # fmt: skip
                for p in t["depends_on"]:
                    _exec(c, "INSERT INTO task_dependencies VALUES (%s, %s, %s)", run, t["id"], p)
            for n, t in enumerate(plan["tasks"]):
                if t["id"] in preset:
                    r = preset[t["id"]]
                    self._finish(
                        c, run, t["id"], None, _synthetic(plan, run, n, r.outcome, r.reason)
                    )
            self._advance(c, run, plan)
        return run

    @staticmethod
    def _created(run: str, plan: dict[str, Any]) -> None:
        with tel.adopt(tel.run_context(run)):
            tel.event("run_created", run_id=run, plan_id=plan["plan_id"],
                      tasks=len(plan["tasks"]))  # fmt: skip

    # -- internal transitions (caller holds the run lock) -----------------

    @staticmethod
    def _lock_run(c: Conn, run: str) -> dict[str, Any]:
        row = _one(c, "SELECT * FROM runs WHERE run_id = %s FOR NO KEY UPDATE", run)
        if row is None:
            raise NotFound("unknown run")
        return row

    @staticmethod
    def _finish(c: Conn, run: str, task: str, attempt: int | None, rec: dict[str, Any]) -> None:
        _exec(
            c,
            "INSERT INTO evidence (run_id, task_id, attempt_no, outcome, record) "
            "VALUES (%s, %s, %s, %s, %s)",
            run,
            task,
            attempt,
            rec["outcome"],
            Json(rec),
        )
        _exec(c, "UPDATE tasks SET state = %s, lease_owner = NULL, lease_until = NULL "
                 "WHERE run_id = %s AND task_id = %s", rec["outcome"], run, task)  # fmt: skip
        _audit(c, run, task, "coordinator", f"task_{rec['outcome']}", rec["reason"][:500])

    def _advance(self, c: Conn, run: str, plan: dict[str, Any]) -> None:
        """Unblock or skip waiting tasks, then finalize the run if all are done."""
        state = {r["task_id"]: r["state"] for r in
                 _all(c, "SELECT task_id, state FROM tasks WHERE run_id = %s", run)}  # fmt: skip
        for n, t in enumerate(plan["tasks"]):  # topological order
            if state[t["id"]] != "BLOCKED":
                continue
            bad = [p for p in t["depends_on"] if state[p] not in ACTIVE and state[p] != "SUCCESS"]
            if bad:
                self._finish(
                    c,
                    run,
                    t["id"],
                    None,
                    _synthetic(
                        plan, run, n, Outcome.SKIPPED, f"prerequisite did not succeed: {bad[0]}"
                    ),
                )
                state[t["id"]] = "SKIPPED"
            elif all(state[p] == "SUCCESS" for p in t["depends_on"]):
                _exec(c, "UPDATE tasks SET state = 'READY', ready_at = clock_timestamp() "
                         "WHERE run_id = %s AND task_id = %s", run, t["id"])  # fmt: skip
                state[t["id"]] = "READY"
                if self.outbox:
                    _exec(c, "INSERT INTO outbox (run_id, task_id) VALUES (%s, %s)", run, t["id"])
                self._local.hinted = True
        if any(s in ACTIVE for s in state.values()):
            return
        records = [r["record"] for r in _all(
            c, "SELECT e.record FROM evidence e JOIN tasks t USING (run_id, task_id) "
               "WHERE run_id = %s ORDER BY t.position", run)]  # fmt: skip
        if len(records) != len(plan["tasks"]):
            raise ToolError("run is missing evidence")
        with tel.adopt(tel.run_context(run)):
            summary = summarize(plan, {r["task_id"]: result_from_record(r) for r in records},
                                records)  # fmt: skip
        row = _one(c, "SELECT cancel_requested, trace_link, " + _AGE.format("created_at")
                   + " AS age FROM runs WHERE run_id = %s", run)  # fmt: skip
        assert row
        final = _RUN_STATE[summary["verdict"]]
        if row["cancel_requested"]:
            summary["flags"].append(
                {"level": "INCONCLUSIVE", "code": "run_canceled", "subject": run}
            )
            if summary["verdict"] in ("PASS", "INCONCLUSIVE"):
                summary["verdict"], final = "INCONCLUSIVE", "CANCELED"
        _exec(c, "UPDATE runs SET state = %s, summary = %s, finished_at = clock_timestamp() "
                 "WHERE run_id = %s", final, Json(summary), run)  # fmt: skip
        _audit(c, run, None, "coordinator", f"run_{final}")
        if tel.observing():
            self._later(self._finished, run, plan["plan_id"], final, row["age"],
                        row["trace_link"])  # fmt: skip
            self._later(tel.coverage_gaps, summary["flags"])

    @staticmethod
    def _finished(run: str, plan_id: str, state: str, age: float, link: str | None) -> None:
        tel.record("runs", state=state)
        tel.record("run.duration", age, state=state)
        up = tel.parse(link)
        tel.past_span("run", None, age, fixed=tel.run_context(run), links=[up] if up else [],
                      error=state if state == "ERROR" else "", run_id=run, plan_id=plan_id,
                      state=state)  # fmt: skip
        with tel.adopt(tel.run_context(run)):
            tel.event("run_finished", run_id=run, state=state, duration_ms=round(age * 1000))

    def _retry_or_finish(self, c: Conn, run: dict[str, Any], t: dict[str, Any],
                         rec: dict[str, Any], why: str = "infra") -> None:  # fmt: skip
        if t["attempts"] < t["max_attempts"] and not run["cancel_requested"]:
            if tel.observing():
                self._later(tel.record, "retries", reason=why)
                self._later(tel.event, "retry_scheduled", run_id=t["run_id"],
                            task_id=t["task_id"], attempt=t["attempts"], reason=why)  # fmt: skip
            delay = self.settings.backoff_seconds * 2 ** (t["attempts"] - 1)
            _exec(
                c,
                "UPDATE tasks SET state = 'RETRY_WAIT', lease_owner = NULL, lease_until = NULL, "
                "ready_at = clock_timestamp() + make_interval(secs => %s) "
                "WHERE run_id = %s AND task_id = %s",
                delay,
                t["run_id"],
                t["task_id"],
            )
            _audit(
                c, t["run_id"], t["task_id"], "coordinator", "task_RETRY_WAIT", rec["reason"][:500]
            )
        else:
            self._finish(c, t["run_id"], t["task_id"], t["attempts"], rec)

    # -- worker protocol --------------------------------------------------

    def claim(self, worker: str) -> Lease | None:
        with self.tx("claim") as c:
            t = _one(c, CLAIM_SQL)
            return None if t is None else self._lease(c, t, worker, None)

    def claim_for(
        self, worker: str, request_id: str, hint: tuple[str, str, str] | None = None
    ) -> tuple[Lease | None, bool]:
        """Claim for a registered worker. Returns (lease, draining).

        The worker row lock serializes one worker's claims, which makes the
        concurrency limit and the request-id check exact. Lock order is
        worker, then task; nothing takes them the other way round.
        `hint` is (run, task, delivery) and restricts the claim to that task.
        """
        with self.tx("claim") as c:
            w = _one(c, "UPDATE workers SET last_seen = clock_timestamp() "
                        "WHERE worker_id = %s RETURNING *", worker)  # fmt: skip
            if w is None:
                raise NotFound("unknown worker")
            prior = _one(
                c,
                "SELECT a.run_id, a.task_id, t.position, a.attempt_no, "
                "a.fencing_token FROM attempts a JOIN tasks t USING (run_id, task_id) "
                "WHERE a.worker_id = %s AND a.request_id = %s",
                worker,
                request_id,
            )
            if prior:
                lease = Lease(prior["run_id"], prior["task_id"], prior["position"],
                              prior["attempt_no"], prior["fencing_token"], worker)  # fmt: skip
                return (lease if self._held(c, lease) else None), False
            if w["state"] == "DRAINING":
                return None, True
            held = _one(c, "SELECT count(*) n FROM tasks WHERE state IN ('LEASED', 'RUNNING') "
                           "AND lease_owner = %s", worker)  # fmt: skip
            if held and held["n"] >= w["max_concurrency"]:
                return None, False
            if hint:
                t = _one(c, CLAIM_HINTED_SQL, hint[0], hint[1], w["capabilities"])
                return (self._lease(c, t, worker, request_id, hint[2]) if t else None), False
            t = _one(c, CLAIM_CAPABLE_SQL, w["capabilities"])
            return (None if t is None else self._lease(c, t, worker, request_id)), False

    def _lease(self, c: Conn, t: dict[str, Any], worker: str, request_id: str | None,
               delivery: str | None = None) -> Lease:  # fmt: skip
        lease = Lease(t["run_id"], t["task_id"], t["position"], t["attempts"] + 1,
                      t["fencing_token"] + 1, worker)  # fmt: skip
        _exec(
            c,
            "UPDATE tasks SET state = 'LEASED', attempts = %s, fencing_token = %s, "
            "lease_owner = %s, lease_until = clock_timestamp() + make_interval(secs => %s) "
            "WHERE run_id = %s AND task_id = %s",
            lease.attempt,
            lease.token,
            worker,
            self.settings.lease_seconds,
            lease.run_id,
            lease.task_id,
        )
        row = _one(c, "INSERT INTO attempts (run_id, task_id, attempt_no, fencing_token, "
                      "worker_id, request_id, delivery, queued_ms) SELECT %s, %s, %s, %s, %s, "
                      "%s, %s, least(greatest(extract(epoch FROM clock_timestamp() - ready_at) "
                      "* 1000, 0), 2000000000)::integer FROM tasks "
                      "WHERE run_id = %s AND task_id = %s RETURNING queued_ms",
                   lease.run_id, lease.task_id, lease.attempt, lease.token, worker,
                   request_id, delivery, lease.run_id, lease.task_id)  # fmt: skip
        _audit(c, lease.run_id, lease.task_id, worker, "task_LEASED", f"token {lease.token}")
        if tel.observing() and row:
            self._later(self._leased, lease, row["queued_ms"] / 1000, bool(delivery))
        return lease

    @staticmethod
    def _leased(lease: Lease, waited: float, hinted: bool) -> None:
        tel.record("dispatch.lag", waited)
        ids: dict[str, Any] = {"run_id": lease.run_id, "task_id": lease.task_id,
                               "attempt": lease.attempt, "worker_id": lease.worker}  # fmt: skip
        tel.past_span("queue.wait", tel.run_context(lease.run_id), waited,
                      via="stream" if hinted else "database", **ids)  # fmt: skip
        with tel.adopt(tel.attempt_context(lease.run_id, lease.position, lease.attempt)):
            tel.event("task_leased", queued_ms=round(waited * 1000), **ids)

    @staticmethod
    def _held(c: Conn, lease: Lease) -> dict[str, Any] | None:
        """Lock the task, and only then read the clock."""
        t = _one(c, "SELECT * FROM tasks WHERE run_id = %s AND task_id = %s FOR UPDATE",
                 lease.run_id, lease.task_id)  # fmt: skip
        if t is None or t["fencing_token"] != lease.token or t["lease_owner"] != lease.worker:
            return None
        live = _one(c, "SELECT %s::timestamptz > clock_timestamp() AS live", t["lease_until"])
        return t if live and live["live"] else None

    def heartbeat(self, lease: Lease) -> str:
        """Extend the lease and mark the task running. Returns ok, cancel, or lost."""
        with self.tx("heartbeat") as c:
            if self._held(c, lease) is None:
                return "lost"
            _exec(c, "UPDATE tasks SET state = 'RUNNING', "
                     "lease_until = clock_timestamp() + make_interval(secs => %s) "
                     "WHERE run_id = %s AND task_id = %s",
                  self.settings.lease_seconds, lease.run_id, lease.task_id)  # fmt: skip
            r = _one(c, "SELECT cancel_requested FROM runs WHERE run_id = %s", lease.run_id)
            return "cancel" if r and r["cancel_requested"] else "ok"

    def complete(self, lease: Lease, rec: dict[str, Any]) -> str:
        """Returns accepted, duplicate, or rejected."""
        rec = json.loads(json.dumps(rec))
        d = digest(rec)
        with self.tx("complete") as c:
            run = self._lock_run(c, lease.run_id)
            _one(c, "SELECT 1 FROM tasks WHERE run_id = %s AND task_id = %s FOR UPDATE",
                 lease.run_id, lease.task_id)  # fmt: skip
            key = (lease.run_id, lease.task_id, lease.attempt)
            prior = _one(c, "SELECT result_digest, " + _AGE.format("started_at") + " AS age "
                            "FROM attempts WHERE run_id = %s AND task_id = %s "
                            "AND attempt_no = %s AND fencing_token = %s AND worker_id = %s",
                         *key, lease.token, lease.worker)  # fmt: skip
            # A replay of an accepted result succeeds even after the lease ended.
            if prior and prior["result_digest"] is not None:
                if prior["result_digest"] == d:
                    return "duplicate"
                _audit(c, lease.run_id, lease.task_id, lease.worker, "conflict_rejected")
                self._rejected(lease, "conflict")
                return "rejected"
            t = self._held(c, lease)
            if t is None or t["attempts"] != lease.attempt:
                _audit(c, lease.run_id, lease.task_id, lease.worker, "stale_rejected",
                       f"token {lease.token}")  # fmt: skip
                self._rejected(lease, "stale")
                return "rejected"
            plan = self._plan(c, run["plan_id"])
            spec = plan["tasks"][t["position"]]
            if (rec["task_id"], rec["revision"], rec["required"]) != (
                spec["id"],
                plan["inputs"]["head"],
                spec["required"],
            ):
                raise InputError("result does not match the leased task")
            outcome = Outcome(rec["outcome"])
            took = rec.get("duration_ms")
            _exec(c, "UPDATE attempts SET finished_at = clock_timestamp(), outcome = %s, "
                     "result_digest = %s, result = %s, finished_ms = %s "
                     "WHERE run_id = %s AND task_id = %s AND attempt_no = %s",
                  str(outcome), d, Json(rec), took if isinstance(took, int) else None,
                  *key)  # fmt: skip
            if tel.observing():
                self._later(_attempt_ended, lease.run_id, lease.task_id, lease.position,
                            lease.attempt, lease.worker, spec["executor"], str(outcome),
                            prior["age"] if prior else 0.0)  # fmt: skip
                if spec["executor"] == "failspec":
                    self._later(tel.fault_assertions, rec["cases"])
            if outcome == Outcome.INFRA_FAILED and not rec.get("final"):
                self._retry_or_finish(c, run, t, rec)
            else:
                self._finish(c, lease.run_id, lease.task_id, lease.attempt, rec)
            self._advance(c, lease.run_id, plan)
            return "accepted"

    def _rejected(self, lease: Lease, why: str) -> None:
        if tel.observing():
            self._later(tel.record, "rejected_completions", reason=why)
            self._later(tel.event, "completion_rejected", logging.WARNING, run_id=lease.run_id,
                        task_id=lease.task_id, attempt=lease.attempt, reason=why)  # fmt: skip

    def find_attempt(self, run: str, task: str, attempt: int, token: int,
                     worker: str) -> tuple[Lease, dict[str, Any] | None, bool] | None:  # fmt: skip
        """Look up an attempt this worker owns: (lease, accepted result, still live).

        Advisory only. `complete` rechecks ownership under lock.
        """
        with self.conn() as c:
            r = _one(c, "SELECT t.position, a.result, coalesce(t.fencing_token = a.fencing_token "
                        "AND t.lease_owner = a.worker_id AND t.lease_until > clock_timestamp(), "
                        "false) AS live FROM attempts a JOIN tasks t USING (run_id, task_id) "
                        "WHERE a.run_id = %s AND a.task_id = %s AND a.attempt_no = %s "
                        "AND a.fencing_token = %s AND a.worker_id = %s",
                     run, task, attempt, token, worker)  # fmt: skip
        if r is None:
            return None
        return Lease(run, task, r["position"], attempt, token, worker), r["result"], r["live"]

    def attempt_referenced(self, run: str, position: int, attempt: int) -> bool | None:
        """True if the attempt is live or backs accepted evidence; None if unknown."""
        with self.conn() as c:
            r = _one(c, "SELECT a.outcome IS NULL OR EXISTS (SELECT 1 FROM evidence e "
                        "WHERE e.run_id = a.run_id AND e.task_id = a.task_id "
                        "AND e.attempt_no = a.attempt_no "
                        "AND json_array_length(e.record->'artifacts') > 0) AS keep "
                        "FROM attempts a JOIN tasks t USING (run_id, task_id) "
                        "WHERE a.run_id = %s AND t.position = %s AND a.attempt_no = %s",
                     run, position, attempt)  # fmt: skip
        return None if r is None else bool(r["keep"])

    # -- registered workers -----------------------------------------------

    def register_worker(self, name: str, secret_hash: str, capabilities: list[str],
                        concurrency: int) -> str:  # fmt: skip
        wid = f"worker-{uuid.uuid4().hex[:12]}"
        with self.tx("register") as c:
            _exec(c, "INSERT INTO workers (worker_id, name, secret_hash, capabilities, "
                     "max_concurrency) VALUES (%s, %s, %s, %s, %s)",
                  wid, name, secret_hash, capabilities, concurrency)  # fmt: skip
        return wid

    def worker(self, wid: str) -> WorkerInfo | None:
        with self.conn() as c:
            w = _one(c, "SELECT secret_hash, state FROM workers WHERE worker_id = %s", wid)
        return WorkerInfo(wid, w["secret_hash"], w["state"] == "DRAINING") if w else None

    def seen(self, wid: str) -> None:
        with self.conn() as c:
            _exec(c, "UPDATE workers SET last_seen = clock_timestamp() WHERE worker_id = %s", wid)

    def drain_worker(self, wid: str) -> int:
        """Stop giving this worker new tasks. Returns how many it still holds."""
        with self.tx("drain") as c:
            if not _exec(c, "UPDATE workers SET state = 'DRAINING' WHERE worker_id = %s", wid):
                raise NotFound("unknown worker")
            self._local.hinted = True
            r = _one(c, "SELECT count(*) n FROM tasks WHERE state IN ('LEASED', 'RUNNING') "
                        "AND lease_owner = %s", wid)  # fmt: skip
            return int(r["n"]) if r else 0

    def list_workers(self) -> list[dict[str, Any]]:
        with self.conn() as c:
            rows = _all(
                c,
                "SELECT worker_id, name, capabilities, max_concurrency, state, "
                "registered_at, last_seen, (SELECT count(*) FROM tasks t WHERE "
                "t.state IN ('LEASED', 'RUNNING') AND t.lease_owner = worker_id) "
                "AS active FROM workers ORDER BY registered_at DESC LIMIT 500",
            )
        return [{**r, "registered_at": r["registered_at"].isoformat(),
                 "last_seen": r["last_seen"].isoformat()} for r in rows]  # fmt: skip

    # -- maintenance ------------------------------------------------------

    def reap(self) -> int:
        """Recover expired leases and release retries whose backoff has passed."""
        promote = ("UPDATE tasks SET state = 'READY' WHERE (run_id, task_id) IN ("
                   "SELECT run_id, task_id FROM tasks WHERE state = 'RETRY_WAIT' "
                   "AND ready_at <= clock_timestamp() FOR UPDATE SKIP LOCKED)")  # fmt: skip
        with self.conn() as c:
            if self.outbox:
                if _exec(c, f"WITH p AS ({promote} RETURNING run_id, task_id) "
                            "INSERT INTO outbox (run_id, task_id) SELECT * FROM p"):  # fmt: skip
                    self.ready.set()
                    self.wake()
            elif _exec(c, promote):
                self.wake()
            runs = [r["run_id"] for r in _all(c, EXPIRED_SQL)]
        count = 0
        for run_id in runs:
            with self.tx("reap") as c:
                run = self._lock_run(c, run_id)
                plan = self._plan(c, run["plan_id"])
                expired = _all(c, "SELECT * FROM tasks WHERE run_id = %s AND state IN "
                                  "('LEASED', 'RUNNING') AND lease_until <= clock_timestamp() "
                                  "ORDER BY position FOR UPDATE", run_id)  # fmt: skip
                for t in expired:
                    gone = _one(
                        c,
                        "UPDATE attempts SET finished_at = clock_timestamp(), outcome = 'EXPIRED', "
                        "finished_ms = round(extract(epoch FROM clock_timestamp() - started_at) "
                        "* 1000)::bigint "
                        "WHERE run_id = %s AND task_id = %s AND attempt_no = %s RETURNING "
                        + _AGE.format("started_at")
                        + " AS held, "
                        + _AGE.format("%s::timestamptz")
                        + " AS late",
                        run_id,
                        t["task_id"],
                        t["attempts"],
                        t["lease_until"],
                    )
                    if tel.observing() and gone:
                        self._later(tel.record, "lease_expirations")
                        self._later(tel.record, "recovery.delay", gone["late"])
                        self._later(_attempt_ended, run_id, t["task_id"], t["position"],
                                    t["attempts"], t["lease_owner"],
                                    plan["tasks"][t["position"]]["executor"], "EXPIRED",
                                    gone["held"])  # fmt: skip
                    _exec(
                        c,
                        "UPDATE tasks SET fencing_token = fencing_token + 1 "
                        "WHERE run_id = %s AND task_id = %s",
                        run_id,
                        t["task_id"],
                    )
                    if run["cancel_requested"]:
                        rec = _synthetic(
                            plan, run_id, t["position"], Outcome.CANCELED, "run canceled"
                        )
                        self._finish(c, run_id, t["task_id"], t["attempts"], rec)
                    else:
                        rec = _synthetic(plan, run_id, t["position"], Outcome.INFRA_FAILED,
                                         "lease expired")  # fmt: skip
                        self._retry_or_finish(c, run, t, rec, "expired")
                    count += 1
                if expired:
                    self._advance(c, run_id, plan)
        return count

    def cancel(self, run_id: str) -> None:
        with self.tx("cancel") as c:
            run = self._lock_run(c, run_id)
            if run["state"] != "RUNNING" or run["cancel_requested"]:
                return
            _exec(c, "UPDATE runs SET cancel_requested = true WHERE run_id = %s", run_id)
            _audit(c, run_id, None, "api", "cancel_requested")
            plan = self._plan(c, run["plan_id"])
            for t in _all(
                c,
                "SELECT task_id, position FROM tasks WHERE run_id = %s AND state IN "
                "('BLOCKED', 'READY', 'RETRY_WAIT') ORDER BY position FOR UPDATE",
                run_id,
            ):
                self._finish(
                    c,
                    run_id,
                    t["task_id"],
                    None,
                    _synthetic(plan, run_id, t["position"], Outcome.CANCELED, "run canceled"),
                )
            self._advance(c, run_id, plan)

    # -- queries ----------------------------------------------------------

    def plan_for_run(self, run_id: str) -> dict[str, Any]:
        with self.conn() as c:
            row = _one(c, "SELECT plan_id FROM runs WHERE run_id = %s", run_id)
            if row is None:
                raise NotFound("unknown run")
            return self._plan(c, row["plan_id"])

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        """Newest runs first. Verdicts come from the stored summary."""
        with self.conn() as c:
            rows = _all(c, "SELECT run_id, plan_id, state, created_at, finished_at, "
                           "summary ->> 'verdict' AS verdict FROM runs "
                           "ORDER BY created_at DESC LIMIT %s", limit)  # fmt: skip
        return [{"run_id": r["run_id"], "plan_id": r["plan_id"], "state": r["state"],
                 "verdict": r["verdict"], "started_at": r["created_at"].isoformat(),
                 "finished_at": r["finished_at"].isoformat() if r["finished_at"] else None}
                for r in rows]  # fmt: skip

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self.conn() as c, c.transaction():
            c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            run = _one(c, "SELECT * FROM runs WHERE run_id = %s", run_id)
            if run is None:
                raise NotFound("unknown run")
            plan = self._plan(c, run["plan_id"])
            tasks = _all(c, "SELECT t.task_id, t.state, t.attempts, t.lease_owner, e.record "
                            "FROM tasks t LEFT JOIN evidence e USING (run_id, task_id) "
                            "WHERE run_id = %s ORDER BY position", run_id)  # fmt: skip
            attempts = _all(
                c,
                "SELECT task_id, attempt_no, fencing_token, worker_id, outcome "
                "FROM attempts WHERE run_id = %s ORDER BY started_at, attempt_no",
                run_id,
            )
            events = _all(c, "SELECT task_id, actor, event, detail, at FROM audit_events "
                             "WHERE run_id = %s ORDER BY event_id", run_id)  # fmt: skip
        end = run["finished_at"]
        doc = {
            "schema": RUN_SCHEMA, "kind": "run", "run_id": run_id, "plan_id": run["plan_id"],
            "state": "RUNNING", "mode": plan["mode"], "base": plan["effective_base"],
            "head": plan["inputs"]["head"], "started_at": run["created_at"].isoformat(),
            "tasks": [t["record"] for t in tasks if t["record"]],
            **(run["summary"] or {}),
            "run_state": run["state"], "cancel_requested": run["cancel_requested"],
            "task_states": [{k: t[k] for k in ("task_id", "state", "attempts", "lease_owner")}
                            for t in tasks],
            "attempts": attempts,
            "events": [{**e, "at": e["at"].isoformat()} for e in events],
        }  # fmt: skip
        if end:
            doc["finished_at"] = end.isoformat()
            doc["duration_ms"] = round((end - run["created_at"]).total_seconds() * 1000)
        return doc

    def timings(self, run_id: str) -> dict[str, Any]:
        """Per-attempt timing and the run's age, for the run summary."""
        with self.conn() as c:
            run = _one(c, "SELECT " + _AGE.format("created_at").replace(
                "clock_timestamp()", "coalesce(finished_at, clock_timestamp())")
                       + " AS age FROM runs WHERE run_id = %s", run_id)  # fmt: skip
            if run is None:
                raise NotFound("unknown run")
            rows = _all(c, "SELECT task_id, attempt_no, worker_id, outcome, queued_ms, "
                           "coalesce(finished_ms, round(extract(epoch FROM "
                           "coalesce(finished_at, clock_timestamp()) - started_at) "
                           "* 1000)::bigint) AS duration_ms, "
                           "round(extract(epoch FROM started_at - "
                           "(SELECT created_at FROM runs WHERE run_id = %s)) * 1000)::bigint "
                           "AS start_ms FROM attempts "
                           "WHERE run_id = %s ORDER BY started_at, attempt_no",
                           run_id, run_id)  # fmt: skip
        return {"elapsed_ms": round(run["age"] * 1000),
                "attempts": rows}  # fmt: skip

    def gauges(self) -> dict[str, float]:
        """Current queue state. Task and outbox counts use partial indexes."""
        with self.conn() as c:
            r = _one(c, """SELECT
                (SELECT count(*) FROM tasks WHERE state = 'READY') AS ready,
                (SELECT count(*) FROM tasks WHERE state = 'RETRY_WAIT') AS retry_wait,
                (SELECT count(*) FROM tasks WHERE state IN ('LEASED', 'RUNNING')) AS leased,
                (SELECT coalesce(extract(epoch FROM clock_timestamp() - min(ready_at)), 0)
                   FROM tasks WHERE state = 'READY') AS oldest,
                (SELECT coalesce(sum(max_concurrency), 0) FROM workers WHERE state = 'ACTIVE'
                   AND last_seen > clock_timestamp() - make_interval(secs => %s)) AS capacity,
                (SELECT count(*) FROM outbox WHERE published_at IS NULL) AS backlog""",
                     max(self.settings.lease_seconds, 30))  # fmt: skip
        return {k: float(v) for k, v in (r or {}).items()}

    def counts(self) -> dict[str, dict[str, int]]:
        with self.conn() as c:
            return {
                name: {r["k"]: r["n"] for r in _all(c, sql)}
                for name, sql in (
                    ("runs", "SELECT state k, count(*) n FROM runs GROUP BY 1"),
                    ("tasks", "SELECT state k, count(*) n FROM tasks GROUP BY 1"),
                    (
                        "attempts",
                        "SELECT coalesce(outcome, 'ACTIVE') k, count(*) n FROM attempts GROUP BY 1",
                    ),
                    (
                        "rejections",
                        "SELECT event k, count(*) n FROM audit_events "
                        "WHERE event LIKE '%%rejected' GROUP BY 1",
                    ),
                )
            }

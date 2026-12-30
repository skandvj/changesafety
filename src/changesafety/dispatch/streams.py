"""Optional Redis Streams delivery of "task is ready" hints.

PostgreSQL stays authoritative. A stream entry only suggests which task to try;
the lease is always taken in the database. The coordinator reads the stream on
each worker's behalf, so workers never hold Redis credentials.
"""

import logging
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from changesafety import telemetry as tel
from changesafety.errors import ChangeSafetyError
from changesafety.storage.postgres import Lease, PgStore, _all, _exec, _one

log = logging.getLogger("changesafety")
GROUP = "workers"


class _Stats(Counter[str]):
    def __setitem__(self, key: str, value: int) -> None:
        delta = value - self[key]
        super().__setitem__(key, value)
        if delta > 0 and key in tel.LABELS["event"]:
            tel.record("dispatch_events", delta, event=key)


def _entry(run: str, task: str, traceparent: str = "") -> dict[str, str]:
    return {"run": run, "task": task, **({"traceparent": traceparent} if traceparent else {})}


@dataclass(frozen=True)
class StreamSettings:
    stream: str = "changesafety:ready"
    publish_every: float = 0.5
    batch: int = 100
    max_publish_attempts: int = 5
    publish_backoff: float = 0.5
    reclaim_after: float | None = None  # default: one lease
    max_deliveries: int = 5
    reconcile_every: float = 5.0
    reconcile_after: float = 10.0
    reconcile_cap: float = 300.0
    cooldown: float = 2.0  # how long to avoid Redis after an error
    retention: float = 86400.0
    max_length: int = 100_000


class StreamDispatch:
    def __init__(self, store: PgStore, url: str, cfg: StreamSettings = StreamSettings(),
                 failpoint: Callable[[str], None] = lambda _: None) -> None:  # fmt: skip
        self.store, self.cfg, self.failpoint = store, cfg, failpoint
        self.r: Any = redis.Redis.from_url(
            url, decode_responses=True, protocol=2, socket_timeout=8,
            socket_connect_timeout=1, retry=Retry(NoBackoff(), 0), max_connections=64)  # fmt: skip
        self.reclaim_ms = int((cfg.reclaim_after or store.settings.lease_seconds) * 1000)
        self.stats: Counter[str] = _Stats()
        self._down_until = 0.0
        self._group = False
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        store.outbox = True

    # -- health -----------------------------------------------------------

    @property
    def degraded(self) -> bool:
        return time.monotonic() < self._down_until

    def _failed(self, exc: Exception) -> None:
        if not self.degraded:
            log.warning("redis unavailable, falling back to PostgreSQL: %s", type(exc).__name__)
        self.stats["redis_errors"] += 1
        self._down_until = time.monotonic() + self.cfg.cooldown
        self._group = False

    def _ensure_group(self) -> None:
        if self._group:
            return
        try:
            self.r.xgroup_create(self.cfg.stream, GROUP, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        self._group = True

    def status(self) -> dict[str, int]:
        with self.store.conn() as c:
            row = _one(c, "SELECT count(*) n FROM outbox WHERE published_at IS NULL")
        return {**self.stats, "degraded": int(self.degraded),
                "outbox_backlog": int(row["n"]) if row else 0}  # fmt: skip

    # -- publishing -------------------------------------------------------

    def publish(self) -> int:
        """Send committed hints. No transaction is open while talking to Redis."""
        with self.store.conn() as c:
            rows = _all(c, "SELECT event_id, run_id, task_id, attempts FROM outbox "
                           "WHERE published_at IS NULL AND available_at <= clock_timestamp() "
                           "ORDER BY event_id LIMIT %s", self.cfg.batch)  # fmt: skip
            if not rows:
                return 0
            ids = [r["event_id"] for r in rows]
            self.failpoint("publish:before")
            try:
                self._ensure_group()
                pipe = self.r.pipeline(transaction=False)
                for r in rows:
                    ctx = None
                    if tel.enabled():
                        ctx = tel.past_span("dispatch.publish", tel.run_context(r["run_id"]), 0,
                                            kind="producer", task_id=r["task_id"])  # fmt: skip
                    entry = _entry(r["run_id"], r["task_id"], ctx.header() if ctx else "")
                    pipe.xadd(self.cfg.stream, entry,
                              maxlen=self.cfg.max_length, approximate=True)  # fmt: skip
                pipe.execute()
            except redis.RedisError as exc:
                self._failed(exc)
                self.stats["publish_failures"] += len(ids)
                # After the last attempt the hint is dropped; the reconciler covers it.
                _exec(c, "UPDATE outbox SET attempts = attempts + 1, "
                         "available_at = clock_timestamp() + make_interval(secs => "
                         "%s * power(2, attempts)), published_at = CASE WHEN attempts + 1 >= %s "
                         "THEN clock_timestamp() END WHERE event_id = ANY(%s)",
                      self.cfg.publish_backoff, self.cfg.max_publish_attempts, ids)  # fmt: skip
                return 0
            self.failpoint("publish:after")
            _exec(c, "UPDATE outbox SET published_at = clock_timestamp(), "
                     "attempts = attempts + 1 WHERE event_id = ANY(%s)", ids)  # fmt: skip
        self.stats["published"] += len(ids)
        return len(ids)

    def reconcile(self) -> int:
        """Re-announce READY tasks whose hint seems lost, backing off each time."""
        with self.store.conn() as c, c.transaction():
            got = _one(c, "SELECT pg_try_advisory_xact_lock(727002) AS ok")
            if not (got and got["ok"]):
                return 0
            n = _exec(c, """
                INSERT INTO outbox (run_id, task_id, kind)
                SELECT t.run_id, t.task_id, 'reconcile' FROM tasks t
                CROSS JOIN LATERAL (
                    SELECT count(*) FILTER (WHERE o.kind = 'reconcile') AS tries,
                           max(o.created_at) AS last,
                           bool_or(o.published_at IS NULL) AS pending
                    FROM outbox o WHERE o.run_id = t.run_id AND o.task_id = t.task_id
                      AND o.created_at >= t.ready_at) h
                WHERE t.state = 'READY' AND NOT coalesce(h.pending, false)
                  AND greatest(t.ready_at, h.last) + make_interval(secs =>
                      least(%s * power(2, least(h.tries, 10)), %s)) <= clock_timestamp()
                ORDER BY t.ready_at LIMIT %s""",
                      self.cfg.reconcile_after, self.cfg.reconcile_cap, self.cfg.batch)  # fmt: skip
            _exec(c, "DELETE FROM outbox o USING tasks t WHERE t.run_id = o.run_id "
                     "AND t.task_id = o.task_id AND t.state <> 'READY' "
                     "AND o.published_at < clock_timestamp() - make_interval(secs => %s)",
                  self.cfg.retention)  # fmt: skip
        self.stats["reconciled"] += n
        return n

    def _loop(self) -> None:
        last = time.monotonic()
        while not self._stop.is_set():
            self.store.ready.clear()
            try:
                if not self.degraded:
                    if time.monotonic() - last >= self.cfg.reconcile_every:
                        self.reconcile()
                        self._prune_consumers()
                        last = time.monotonic()
                    while self.publish() == self.cfg.batch:
                        pass
            except redis.RedisError as exc:
                self._failed(exc)
            except (psycopg.Error, ChangeSafetyError) as exc:
                log.warning("dispatcher: %s", exc)
            self.store.ready.wait(self.cfg.publish_every)

    def _prune_consumers(self) -> None:
        self._ensure_group()
        for con in self.r.xinfo_consumers(self.cfg.stream, GROUP):
            if con["pending"] == 0 and con["idle"] > 600_000:
                self.r.xgroup_delconsumer(self.cfg.stream, GROUP, con["name"])

    def start(self) -> "StreamDispatch":
        self._thread.start()
        return self

    def halt(self) -> None:
        self._stop.set()
        self.store.ready.set()
        if self._thread.is_alive():
            self._thread.join()

    def stop(self) -> None:
        self.halt()
        self.r.close()

    # -- consuming --------------------------------------------------------

    def _ack(self, delivery: str) -> None:
        pipe = self.r.pipeline(transaction=True)
        pipe.xack(self.cfg.stream, GROUP, delivery)
        pipe.xdel(self.cfg.stream, delivery)  # one group, so acked entries can go
        pipe.execute()
        self.stats["acked"] += 1

    def ack(self, lease: Lease) -> None:
        """Call only after the outcome is durable. A lost ack is reclaimed later."""
        if self.degraded:
            return
        with self.store.conn() as c:
            row = _one(c, "SELECT delivery FROM attempts WHERE run_id = %s AND task_id = %s "
                          "AND attempt_no = %s AND outcome IS NOT NULL",
                       lease.run_id, lease.task_id, lease.attempt)  # fmt: skip
        if not row or not row["delivery"]:
            return
        self.failpoint("ack:before")
        try:
            self._ack(row["delivery"])
        except redis.RedisError as exc:
            self._failed(exc)
        self.failpoint("ack:after")

    def _next(self, worker: str, wait: float, reclaim: bool) -> tuple[str, dict[str, str]] | None:
        self._ensure_group()
        if reclaim:
            res = self.r.xautoclaim(self.cfg.stream, GROUP, worker, self.reclaim_ms, "0-0", 1)
            if res[1]:
                mid, fields = res[1][0]
                self.stats["reclaimed"] += 1
                info = self.r.xpending_range(self.cfg.stream, GROUP, mid, mid, 1)
                if info and info[0]["times_delivered"] > self.cfg.max_deliveries:
                    self._ack(mid)
                    self.stats["dropped"] += 1
                    return None
                return str(mid), fields or {}
        end, got = time.monotonic() + wait, None
        while not got and not self._stop.is_set():
            left = end - time.monotonic()
            block = max(int(min(left, 1.0) * 1000), 1) if left > 0 else None
            got = self.r.xreadgroup(GROUP, worker, {self.cfg.stream: ">"}, count=1, block=block)
            if left <= 1.0:
                break
        if not got:
            return None
        mid, fields = got[0][1][0]
        return str(mid), fields or {}

    def _settle(self, worker: str, mid: str, run: str, task: str, tp: str = "") -> bool:
        """Dispose of a hint that gave no lease. True if this worker should stop reading."""
        with self.store.conn() as c:
            t = _one(c, "SELECT t.state, a.delivery FROM tasks t LEFT JOIN attempts a "
                        "ON a.run_id = t.run_id AND a.task_id = t.task_id "
                        "AND a.attempt_no = t.attempts WHERE t.run_id = %s AND t.task_id = %s",
                     run, task)  # fmt: skip
        if t and t["state"] in ("LEASED", "RUNNING") and t["delivery"] == mid:
            return False  # its holder is alive; keep it pending
        if t and t["state"] == "READY":
            # Meant for a different worker, or briefly locked. Hand it on.
            pipe = self.r.pipeline(transaction=True)
            pipe.xadd(self.cfg.stream, _entry(run, task, tp))
            pipe.xack(self.cfg.stream, GROUP, mid)
            pipe.xdel(self.cfg.stream, mid)
            pipe.execute()
            self.stats["passed_on"] += 1
            return True
        self._ack(mid)
        self.stats["stale"] += 1
        return False

    def acquire(self, worker: str, request_id: str,
                wait: float) -> tuple[Lease | None, bool]:  # fmt: skip
        if self.degraded:
            return self._fallback(worker, request_id)
        with self.store.conn() as c:
            w = _one(c, "UPDATE workers SET last_seen = clock_timestamp() WHERE worker_id = %s "
                        "RETURNING state, max_concurrency, "
                        "EXISTS (SELECT 1 FROM attempts WHERE worker_id = %s AND request_id = %s) "
                        "AS replay, (SELECT count(*) FROM tasks WHERE state IN "
                        "('LEASED', 'RUNNING') AND lease_owner = %s) AS held",
                     worker, worker, request_id, worker)  # fmt: skip
        if w is None or w["replay"] or w["state"] == "DRAINING":
            return self.store.claim_for(worker, request_id)
        if w["held"] >= w["max_concurrency"]:
            return None, False
        end, reclaim = time.monotonic() + wait, True
        try:
            for _ in range(20):  # bound the work spent on stale hints
                msg = self._next(worker, max(end - time.monotonic(), 0), reclaim)
                reclaim = False
                if msg is None:
                    return None, False
                mid, f = msg
                run, task = f.get("run", ""), f.get("task", "")
                if not run or not task or "\0" in run + task:
                    self._ack(mid)
                    self.stats["dropped"] += 1
                    continue
                self.failpoint("consume:before_claim")
                lease, draining = self.store.claim_for(worker, request_id, (run, task, mid))
                if lease:
                    self.stats["delivered"] += 1
                    if tel.enabled():
                        # Entries are untrusted: only this run's own trace is followed.
                        up = tel.within(f.get("traceparent"), tel.run_context(run))
                        mine = tel.attempt_context(run, lease.position, lease.attempt)
                        tel.past_span("dispatch.consume", up, 0, kind="consumer", links=[mine],
                                      task_id=task)  # fmt: skip
                    return lease, False
                if self._settle(worker, mid, run, task, f.get("traceparent", "")) or draining:
                    if draining:
                        return None, True
                    return self.store.claim_for(worker, request_id)
                if time.monotonic() > end + 1:
                    break
            return None, False
        except redis.RedisError as exc:
            self._failed(exc)
            return self._fallback(worker, request_id)

    def _fallback(self, worker: str, request_id: str) -> tuple[Lease | None, bool]:
        self.stats["fallback_polls"] += 1
        return self.store.claim_for(worker, request_id)

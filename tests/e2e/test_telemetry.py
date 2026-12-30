"""Telemetry for local runs: content, privacy, isolation from failures, and export."""

import json
import logging
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from changesafety import telemetry as tel
from changesafety.cli.main import main
from changesafety.errors import InputError
from changesafety.evidence.summary import render_summary, run_summary
from changesafety.executors.contract import ExecutionResult, Outcome
from changesafety.executors.runner import task_record
from changesafety.telemetry.setup import JsonFormatter, configured
from tests.harness import FakeExecutor, Harness, outcomes
from tests.helpers import dump, gh
from tests.observe import Broken
from tests.unit.test_failspec import Rig

ROOT = Path(__file__).parents[2]
GOOD = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"


def harness(repo, tmp_path, script=None):
    h = Harness(repo, tmp_path, FakeExecutor(script))
    repo.append(gh("lighting"))
    return h


@pytest.mark.parametrize("bad", [
    "", None, 7, "garbage", GOOD.upper(), GOOD + "0", "00-" + "0" * 32 + "-" + "b" * 16 + "-01",
    "00-" + "a" * 32 + "-" + "0" * 16 + "-01", GOOD.replace("00-", "ff-", 1)])  # fmt: skip
def test_malformed_context_ignored(bad):
    assert tel.parse(bad) is None


def test_context_roundtrip_and_confinement():
    assert tel.parse(GOOD).header() == GOOD
    mine = tel.run_context("run-1")
    assert mine == tel.run_context("run-1") != tel.run_context("run-2")
    assert tel.within(GOOD, mine) == mine
    child = tel.attempt_context("run-1", 0, 1)
    assert tel.within(child.header(), mine) == child


def test_labels_are_bounded():
    assert tel.bounded("attempts", {"outcome": "SUCCESS", "executor": "evil", "run_id": "x"}) == {
        "outcome": "SUCCESS", "executor": "other"}  # fmt: skip
    for _, _, labels in tel.METRICS.values():
        assert all(k in tel.LABELS for k in labels)


def test_local_run_trace(greenhouse, tmp_path, seen):
    h = harness(greenhouse, tmp_path)
    run = h.run()
    root = seen.one("run")
    assert root.parent is None
    assert root.context.trace_id == tel.run_context(run["run_id"]).trace_id
    assert {s.context.trace_id for s in seen.spans} == {root.context.trace_id}
    assert seen.one("analyze").parent.span_id == root.context.span_id
    assert seen.named("graph.build")[0].parent.span_id == seen.one("analyze").context.span_id
    attempts = {s.context.span_id for s in seen.named("attempt")}
    assert len(attempts) == 2
    assert {s.parent.span_id for s in seen.named("execute")} == attempts
    assert seen.one("policy.evaluate").attributes["verdict"] == "PASS"
    assert seen.metric("runs", state="PASSED") == 1
    assert seen.metric("attempts", outcome="SUCCESS", executor="pytest") == 2
    assert seen.metric("execution.duration", executor="pytest") == 2
    assert seen.metric("plan.duration") == 2  # planning, then re-planning in verify


def test_no_private_content_in_telemetry(greenhouse, tmp_path, seen):
    secret = "hunter2-private"
    h = harness(
        greenhouse, tmp_path, {"lighting-unit": ExecutionResult(Outcome.INFRA_FAILED, secret)}
    )
    greenhouse.write(f"{secret}.txt", secret)
    run = h.run()
    assert run["verdict"] == "ERROR"
    with pytest.raises(InputError), tel.span("x", root=True):
        raise InputError(secret)
    assert seen.one("x").attributes["error.type"] == "invalid_input"
    assert seen.metric("coverage_gaps", kind="unowned_path") == 1
    text = seen.dump()
    for leak in (secret, "test_lighting", "src/greenhouse", str(tmp_path)):
        assert leak not in text


def test_broken_backend_changes_nothing(greenhouse, tmp_path):
    h = harness(greenhouse, tmp_path, {"lighting-unit": Outcome.TEST_FAILED})
    plain = h.run()
    tel.install(Broken())
    try:
        run = h.run()
        with pytest.raises(KeyError), tel.span("x", root=True):
            raise KeyError
    finally:
        tel.install(None)
    assert (run["verdict"], run["flags"], outcomes(run)) == (
        plain["verdict"], plain["flags"], outcomes(plain))  # fmt: skip


def test_failure_while_recording_changes_nothing(greenhouse, tmp_path, seen):
    seen.backend.end = Broken().end
    seen.backend.record = Broken().record
    assert harness(greenhouse, tmp_path).run()["verdict"] == "PASS"
    assert tel.current() is None


def test_failspec_spans_and_counts(tmp_path, seen):
    with tel.span("t", root=True):
        r = Rig(tmp_path, "broken").run()
    assert len(seen.named("failspec.repetition")) == 3
    assert len(seen.named("failspec.during")) == len(seen.named("failspec.after")) == 3
    tel.fault_assertions([{"id": c.id, "outcome": c.outcome} for c in r.cases])
    assert seen.metric("fault_assertions", assertion="responses", result="failed") == 1


def test_json_logs_drop_free_text():
    rec = logging.LogRecord("changesafety", logging.WARNING, "", 0, "failed: %s %s",
                            ("secret", ValueError("secret")), None)  # fmt: skip
    with tel.adopt(None, run_id="run-1"):
        line = JsonFormatter("svc").format(rec)
    doc = json.loads(line)
    assert "secret" not in line
    assert (doc["run_id"], doc["error"], doc["level"]) == ("run-1", "ValueError", "warning")


@pytest.mark.parametrize("bad", ["on", "file:", "otlp:ftp://x", "otlp:http://u:p@host"])
def test_bad_target(bad):
    with pytest.raises(InputError), configured(bad, "t"):
        pass
    assert not tel.enabled()


def cli_args(h, tmp_path):
    plan = h.plan()
    h.store.put_plan(plan)
    (tmp_path / "a.yaml").write_text(dump(h.policy))
    where = ["--repo", str(h.repo.path), "--state-dir", str(h.store.root)]
    args = ["verify", *where, "--local", "--plan", plan["plan_id"],
            "--approval", str(tmp_path / "a.yaml"), "--trust-head", h.head]  # fmt: skip
    return where, [*args, "--format", "json"]


def test_cli_file_export_and_summary(greenhouse, tmp_path, capsys):
    where, args = cli_args(Harness(greenhouse, tmp_path, None), tmp_path)
    # The fake and real executors share a version, so this plan runs for real.
    out = tmp_path / "t.jsonl"
    assert main([*args, "--telemetry", f"file:{out}"]) in (0, 2)
    run = json.loads(capsys.readouterr().out)
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert any(r.get("name") == "run" for r in rows)
    assert any(r["type"] == "metric" for r in rows)
    main(["summary", run["run_id"], *where, "--format", "json"])
    s = json.loads(capsys.readouterr().out)
    assert s["verdict"] == run["verdict"]
    assert s["trace_id"] in {r.get("trace_id") for r in rows}
    assert not tel.enabled()


def test_off_by_default(monkeypatch):
    monkeypatch.delenv("CHANGESAFETY_TELEMETRY", raising=False)
    with configured(None, "t"):
        assert not tel.enabled()


def test_otlp_export(greenhouse, tmp_path):
    hits = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            hits.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with configured(f"otlp:http://127.0.0.1:{srv.server_port}", "t"):
            harness(greenhouse, tmp_path).run()
    finally:
        srv.shutdown()
        srv.server_close()
    assert {"/v1/traces", "/v1/metrics"} <= set(hits)


@pytest.mark.parametrize("hang", [False, True])
def test_c1_collector_outage(greenhouse, tmp_path, hang, capsys):
    h = harness(greenhouse, tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        if hang:
            s.listen(8)  # accepts connections and never answers
        else:
            s.close()
        t0 = time.monotonic()
        with configured(f"otlp:http://127.0.0.1:{port}", "t"):
            assert h.run()["verdict"] == "PASS"
            assert time.monotonic() - t0 < 5
        assert time.monotonic() - t0 < 12
    assert capsys.readouterr().err.count("telemetry export is failing") == 1


def test_summary_reports_faults_and_gaps(greenhouse, tmp_path):
    h = harness(greenhouse, tmp_path)
    greenhouse.write("stray.txt", "x")
    run, plan = h.run(), h.plan()
    plan["tasks"][0]["executor"] = "failspec"
    r = Rig(tmp_path, "broken", "broken", "broken").run()
    run["tasks"][0] = task_record(plan["tasks"][0], r, run["run_id"], h.head, 0, 1, "", 0.0,
                                  tmp_path, "o")  # fmt: skip
    run["tasks"][0]["reason"] = "\x1b[31mred"
    s = run_summary(run, plan)
    assert s["coverage"]["by_kind"] == {"unowned_path": 1}
    assert s["faults"][0]["passed"] == 0
    assert s["faults"][0]["breaches"]
    assert "\x1b" not in render_summary(s)


def test_summary_refuses_plain_http(monkeypatch, capsys):
    monkeypatch.setenv("CHANGESAFETY_API_TOKEN", "t" * 20)
    assert main(["summary", "run-" + "0" * 32, "--coordinator", "http://example.com"]) == 4
    assert "plain http" in capsys.readouterr().err


def test_ci_distinguishes_verdicts(tmp_path):
    res = subprocess.run([sys.executable, ROOT / "examples/ci_verdicts.py", tmp_path / "o"],
                         capture_output=True, text=True)  # fmt: skip
    assert res.returncode == 0, res.stdout + res.stderr

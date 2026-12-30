"""The built dashboard, served against a real coordinator."""

import contextlib
import html
import http.client
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest
import uvicorn

from changesafety.coordinator.api import create_app
from changesafety.executors.contract import CaseResult, ExecutionResult, Outcome
from tests.harness import FakeExecutor
from tests.integration.test_remote import until

DASH = Path(__file__).parents[2] / "dashboard"
NEXT = DASH / "node_modules" / "next" / "dist" / "bin" / "next"
TOKEN = "dashboard-test-token-7f3a9c"
PASSED = "Every required check passed"

pytestmark = pytest.mark.skipif(
    not (shutil.which("node") and NEXT.exists() and (DASH / ".next" / "BUILD_ID").exists()),
    reason="dashboard not built (cd dashboard && npm ci && npm run build)",
)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Page:
    def __init__(self, port, path, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request(method, path)
            r = conn.getresponse()
            self.status, self.headers = r.status, r.headers
            self.body = r.read().decode("utf-8", "replace")
        finally:
            conn.close()
        visible = re.sub(r"<script.*?</script>", "", self.body, flags=re.S)
        self.html = visible
        self.text = html.unescape(re.sub(r"<[^>]+>", "", visible))

    def pills(self):
        return re.findall(r'<span class="pill (?:big )?([^"]*)">([^<]*)</span>', self.html)


@contextlib.contextmanager
def dashboard(url, token=TOKEN, **extra):
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("CHANGESAFETY_")}
    env |= {"CHANGESAFETY_COORDINATOR": url, "CHANGESAFETY_API_TOKEN": token,
            "NEXT_TELEMETRY_DISABLED": "1", **extra}  # fmt: skip
    proc = subprocess.Popen(
        ["node", NEXT, "start", "--hostname", "127.0.0.1", "--port", str(port)],
        cwd=DASH, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip

    def up():
        assert proc.poll() is None, "dashboard exited"
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return True
        except OSError:
            return False

    try:
        until(up)
        yield lambda path, method="GET": Page(port, path, method)
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@contextlib.contextmanager
def coordinator(coord):
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(coord, TOKEN), log_level="error"))
    th = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    th.start()
    try:
        until(lambda: server.started)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        th.join(10)
        sock.close()


@pytest.fixture
def web(env):
    with coordinator(env.coord) as url, dashboard(url) as get:
        yield get


def again(env):
    return env.coord.submit(env.p["plan_id"], uuid.uuid4().hex, env.head)


class WithFiles(FakeExecutor):
    def execute(self, spec, workdir, outdir):
        (outdir / "out #1?.txt").write_text("<script>alert(1)</script>")
        case = CaseResult("tests/t.py::t", "tests/t.py", "passed")
        return ExecutionResult(Outcome.SUCCESS, "<b>bold</b>", 0, (case,), 1,
                               files=("out #1?.txt",))  # fmt: skip


def test_pages_follow_the_stored_run(env, web):
    assert "No runs yet." in web("/").text
    env.coord.executors = {"pytest": WithFiles()}
    run = env.submit("schedule")

    page = web(f"/runs/{run}")
    assert page.status == 200
    assert ("pending", "Running") in page.pills()
    assert "The policy result appears when the run finishes." in page.text
    assert PASSED not in page.text
    assert "No coverage gaps." not in page.text

    env.drain()
    page = web(f"/runs/{run}")
    assert ("PASS", "PASS") in page.pills()
    assert PASSED in page.text
    assert "imported by" in page.text
    assert "line 1: from . import schedule" in page.text
    assert "<b>bold</b>" not in page.html
    assert "&lt;b&gt;bold&lt;/b&gt;" in page.html

    listing = web("/")
    assert ("PASS", "PASS") in listing.pills()
    for p in (page, listing):
        assert TOKEN not in p.body
        assert TOKEN not in str(p.headers)
        assert "frame-ancestors 'none'" in p.headers["Content-Security-Policy"]
    for chunk in set(re.findall(r'src="(/_next/[^"]+)"', page.body)):
        assert TOKEN not in web(chunk).body

    href = re.search(r'href="(/artifact/[^"]+)"', page.html)[1]
    assert href.endswith("/out%20%231%3F.txt")
    art = web(href)
    assert art.status == 200
    assert art.body == "<script>alert(1)</script>"
    assert art.headers["Content-Type"] == "application/octet-stream"
    assert art.headers["Content-Disposition"].startswith("attachment")
    assert art.headers["X-Content-Type-Options"] == "nosniff"
    assert web(f"/artifact/{run}/tasks/0000/1/missing").status == 404
    assert web(href, "POST").status == 405
    assert web("/runs/run-" + "0" * 32).status == 404

    canceled = again(env)
    env.store.cancel(canceled)
    assert ("CANCELED", "CANCELED") in web("/").pills()
    page = web(f"/runs/{canceled}")
    assert "<h1>Canceled</h1>" in page.html
    assert ("INCONCLUSIVE", "INCONCLUSIVE") in page.pills()
    assert PASSED not in page.text


def test_flags_keep_their_level(env, web):
    env.policy["no_checks"] = {"allow_no_diff": True}
    env.save()
    env.p, env.head = env.coord.create_plan(env.base, env.base), env.base
    run = again(env)
    env.drain()
    page = web(f"/runs/{run}")
    assert ("PASS", "PASS") in page.pills()
    assert ("INFO", "INFO") in page.pills()

    env.repo.edit_manifest(lambda d: d["checks"]["units-unit"].update(timeout_seconds=600))
    run = env.submit()
    assert ("FAIL", "Violation") in web(f"/runs/{run}").pills()
    env.drain()
    page = web(f"/runs/{run}")
    assert ("FAIL", "FAIL") in page.pills()
    assert "policy violation" in page.text
    assert ("FAIL", "Violation") not in page.pills()


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://example.invalid:8765", "Refusing to send the API token"),
        ("http://127.0.0.1.example.invalid", "Refusing to send the API token"),
        ("http://127.0.0.1@example.invalid", "cannot include credentials"),
        ("ftp://127.0.0.1", "must start with http:// or https://"),
    ],
)
def test_unsafe_coordinator_address_is_refused(url, message):
    with dashboard(url) as get:
        assert message in get("/").text
        assert get(f"/artifact/run-{'0' * 32}/a").status == 502


def test_silent_coordinator_times_out():
    with socket.socket() as s:  # accepts connections and never answers
        s.bind(("127.0.0.1", 0))
        s.listen(8)
        url = f"http://127.0.0.1:{s.getsockname()[1]}"
        with dashboard(url, CHANGESAFETY_TIMEOUT_SECONDS="1") as get:
            start = time.monotonic()
            assert "did not answer within 1 seconds" in get("/").text
            assert get(f"/artifact/run-{'0' * 32}/a").status == 504
            assert time.monotonic() - start < 15


def test_missing_token_and_unreachable_coordinator():
    url = f"http://127.0.0.1:{free_port()}"
    with dashboard(url, token="") as get:
        assert "Set CHANGESAFETY_API_TOKEN" in get("/").text
    with dashboard(url) as get:
        assert "Cannot reach the coordinator." in get("/").text

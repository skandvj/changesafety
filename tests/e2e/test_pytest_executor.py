"""Real pytest subprocesses against the pinned version."""

import json
import os
import time
import xml.etree.ElementTree as ET

import pytest

from changesafety.cli.main import main
from changesafety.executors.contract import Outcome, TaskSpec
from changesafety.executors.pytest_executor import PytestExecutor, normalize
from tests.harness import Harness, outcomes
from tests.helpers import gh

EX = PytestExecutor()


def execute(tmp_path, files, args=("test_x.py",), timeout=30, skips=(), env=None):
    work, out = tmp_path / "w", tmp_path / "o"
    work.mkdir()
    out.mkdir()
    for name, body in files.items():
        (work / name).write_text(body)
    return EX.execute(
        TaskSpec("t", "pytest", EX.version, args, timeout, env or {}, skips), work, out
    )


OK = "def test_ok():\n    pass\n"


@pytest.mark.parametrize(
    ("body", "outcome", "code"),
    [
        (OK, "SUCCESS", 0),
        ("def test_a():\n    assert 0\n", "TEST_FAILED", 1),
        (
            "import pytest\n@pytest.fixture\ndef f():\n    raise E\ndef test_a(f): pass\n",
            "TEST_FAILED",
            1,
        ),
        (
            "import pytest\n@pytest.fixture\ndef f():\n    yield\n"
            "    raise E\ndef test_a(f): pass\n",
            "TEST_FAILED",
            1,
        ),
        ("def test_a():\n    raise KeyboardInterrupt\n", "CANCELED", 2),
        ("X = 1\n", "UNSUPPORTED", 5),
        (OK + "import pytest\n@pytest.mark.skip\ndef test_s(): pass\n", "UNSUPPORTED", 0),
        (OK + "import pytest\n@pytest.mark.xfail\ndef test_s(): assert 0\n", "UNSUPPORTED", 0),
        (OK + "import pytest\n@pytest.mark.xfail\ndef test_s(): pass\n", "UNSUPPORTED", 0),
        ("import pytest\n@pytest.mark.xfail(strict=True)\ndef test_s(): pass\n", "TEST_FAILED", 1),
        ("import no_such_module_xyz\n", "TEST_FAILED", 2),
        ("import os\ndef test_a():\n    os._exit(0)\n", "UNSUPPORTED", 0),
        ("import os\ndef test_a():\n    os._exit(7)\n", "INFRA_FAILED", 7),
    ],
)
def test_classification(tmp_path, body, outcome, code):
    r = execute(tmp_path, {"test_x.py": body})
    assert (r.outcome, r.exit_code) == (outcome, code), r.reason


def test_module_level_skip(tmp_path):
    r = execute(
        tmp_path,
        {
            "test_x.py": OK,
            "test_y.py": "import pytest\npytest.skip('n', allow_module_level=True)\n",
        },
        args=(".",),
    )
    assert r.outcome == Outcome.UNSUPPORTED


def test_allowed_skip(tmp_path):
    body = OK + "import pytest\n@pytest.mark.skip\ndef test_s(): pass\n"
    assert execute(tmp_path, {"test_x.py": body}, skips=("test_x.py::test_s",)).outcome == "SUCCESS"


def test_check_of_only_allowed_skips(tmp_path):
    body = (
        "import pytest\n"
        "pytestmark = pytest.mark.skip(reason='dashboard not built')\n"
        "def test_s(): pass\n"
    )
    assert execute(tmp_path, {"test_x.py": body}, skips=("test_x.py::test_s",)).outcome == "SUCCESS"


def test_internal_and_usage_errors(tmp_path):
    r = execute(
        tmp_path,
        {
            "test_x.py": OK,
            "conftest.py": "def pytest_collection_modifyitems():\n    raise ValueError\n",
        },
    )
    assert (r.outcome, r.exit_code) == ("INFRA_FAILED", 3)


def test_usage_error(tmp_path):
    r = execute(tmp_path, {"test_x.py": OK}, args=("test_x.py::nope",))
    assert (r.outcome, r.exit_code) == ("INFRA_FAILED", 4)


@pytest.mark.parametrize("code", [3, 4, 6, 42, -9])
def test_other_exit_codes(code):
    assert normalize(code, [], ())[0] == Outcome.INFRA_FAILED


def test_timeout_kills_children(tmp_path):
    pidfile = tmp_path / "pid"
    body = (
        f"import subprocess, time\ndef test_a():\n"
        f"    p = subprocess.Popen(['sleep', '60'])\n"
        f"    open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
        f"    time.sleep(60)\n"
    )
    start = time.monotonic()
    assert execute(tmp_path, {"test_x.py": body}, timeout=3).outcome == Outcome.TIMED_OUT
    assert time.monotonic() - start < 15
    pid = int(pidfile.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("child survived")


def test_environment_requirement_and_isolation(tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "s3cret")
    body = "import os\ndef test_a():\n    assert 'SECRET_TOKEN' not in os.environ\n"
    assert execute(tmp_path, {"test_x.py": body}).outcome == "SUCCESS"


def test_pytest_path_keeps_absolute_tools_and_drops_relative_entries(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f".{os.pathsep}{os.environ['PATH']}")
    body = (
        "import os, shutil\n"
        "def test_a():\n"
        "    parts = [p for p in os.environ['PATH'].split(os.pathsep) if p]\n"
        "    assert parts and all(os.path.isabs(p) for p in parts)\n"
        "    assert shutil.which('git')\n"
    )
    assert execute(tmp_path, {"test_x.py": body}).outcome == "SUCCESS"


def test_unmet_environment(tmp_path):
    assert execute(tmp_path, {"test_x.py": OK}, env={"python": "2.7"}).outcome == "UNSUPPORTED"


@pytest.mark.parametrize(
    "args", [(), ("-x",), ("--pyargs", "os"), ("/etc",), ("../x",), ("@file",), ("-c", "x")]
)
def test_rejected_args(args):
    assert EX.validate(args, {})


def test_p8_runs_committed_content(greenhouse, tmp_path):
    h = Harness(greenhouse, tmp_path, EX)
    h.policy["mode"] = "selected"
    h.repo.append(gh("lighting"))
    h.plan()
    greenhouse.git("checkout", "-q", "--detach", h.head)
    (greenhouse.path / "tests/test_lighting.py").write_text("def test_dirty():\n    assert 0\n")
    run = h.run()
    assert run["verdict"] == "PASS"
    t = run["tasks"][0]
    assert t["revision"] == h.head
    assert t["coverage"] == {"collected": 1, "counts": {"passed": 1}}
    assert {a["path"].split("/")[-1] for a in t["artifacts"]} == {
        "junit.xml",
        "output.log",
        "events.jsonl",
    }
    # mode: selected has no full suite, so the per-test selector does not record.


def test_cli_end_to_end(polyglot, tmp_path, capsys):
    base = polyglot.commit()
    polyglot.write("src/ferry/fares.py", "def fare(zones):\n    return 4 * zones\n")
    head = polyglot.commit(base)
    common = ["--repo", str(polyglot.path)]
    revs = [*common, "--base", base, "--head", head]
    state = [*common, "--state-dir", str(tmp_path / "state"), "--format", "json"]
    assert main(["approval-template", *revs]) == 0
    approval = tmp_path / "approval.yaml"
    approval.write_text(capsys.readouterr().out)

    assert main(["plan", *revs, *state[2:], "--approval", str(approval)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["verdict"] == "NO_VERDICT"

    assert (
        main(
            [
                "verify",
                *state,
                "--local",
                "--plan",
                plan["plan_id"],
                "--approval",
                str(approval),
                "--trust-head",
                head,
            ]
        )
        == 1
    )
    run = json.loads(capsys.readouterr().out)
    assert outcomes(run) == {"booking-unit": "TEST_FAILED", "fares-unit": "TEST_FAILED",
                             "release-check": "SUCCESS", "@full-suite": "TEST_FAILED"}  # fmt: skip
    assert run["shadow"]["missed_failures"] == []
    xml = ET.parse(tmp_path / "state" / "runs" / run["run_id"] / "junit.xml").getroot()
    assert xml[0].get("failures") == "4"
    assert main(["report", run["run_id"], *state]) == 1

    inside = polyglot.path / "approval.yaml"
    inside.write_text(approval.read_text())
    assert main(["plan", *revs, *state[2:], "--approval", str(inside)]) == 4
    assert main(["report", "../x", *state]) == 4


def test_parent_config_ignored(tmp_path):
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = --bogus\n")
    r = execute(tmp_path, {"test_x.py": OK})
    assert r.outcome == "SUCCESS"
    assert r.cases[0].id == "test_x.py::test_ok"


def test_shadow_ci_example(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    import yaml

    root = Path(__file__).parents[2]
    wf = yaml.safe_load((root / ".github/workflows/changesafety-shadow.yml").read_text())
    assert wf["permissions"] == {"contents": "read"}
    assert "pull_request_target" not in wf[True]
    res = subprocess.run([sys.executable, root / "examples/shadow_ci.py", tmp_path / "ev"],
                         capture_output=True, text=True)  # fmt: skip
    assert res.returncode == 0, res.stderr
    assert "verdict=PASS selected=3/5" in res.stdout
    assert (tmp_path / "ev/run/junit.xml").exists()

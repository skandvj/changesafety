"""Experimental usage recording in shadow mode."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from changesafety.cli.main import main
from changesafety.errors import InputError
from changesafety.evidence.render import render_run
from changesafety.executors import usage
from changesafety.executors.pytest_executor import PytestExecutor
from changesafety.executors.runner import verify
from changesafety.planning.planner import make_plan
from tests.harness import Harness
from tests.helpers import dump, manifest

FILES = {
    "src/orchard/__init__.py": "",
    "src/orchard/apples.py": "def pick():\n    return 1\n",
    "src/orchard/pears.py": "def pick():\n    return 2\n",
    "src/orchard/limits.py": "LIMIT = 3\n",
    "src/orchard/basket.py": "from orchard.limits import LIMIT\ndef size():\n    return LIMIT\n",
    "src/orchard/maker.py": "def make():\n    return 4\n",
    "src/orchard/table.py": "from orchard.maker import make\nTABLE = make()\n"
    "def get():\n    return TABLE\n",
    "src/orchard/unused.py": "X = 1\n",
    "src/orchard/data.json": "[1]",
    "tests/conftest.py": "import pytest\nfrom orchard import pears\n"
    "@pytest.fixture(scope='session')\ndef shared():\n    return pears.pick()\n",
    "tests/test_apples.py": "import importlib\ndef test_a():\n"
    "    assert importlib.import_module('orchard.' + 'apples').pick() == 1\n",
    "tests/test_pears.py": "def test_p(shared):\n    assert shared == 2\n",
    "tests/test_more_pears.py": "def test_p(shared):\n    assert shared\n",
    "tests/test_basket.py": "from orchard import basket\ndef test_b():\n    assert basket.size()\n",
    "tests/test_table.py": "from orchard import table\ndef test_t():\n    assert table.get()\n",
    "tests/test_data.py": "import json, pathlib\ndef test_d():\n"
    "    assert json.loads(pathlib.Path('src/orchard/data.json').read_text())\n",
    "README.md": "hi\n",
}


@pytest.fixture
def h(repo, tmp_path):
    doc = manifest(ignored_paths=["README.md"],
                   full_suite={"executor": "pytest", "args": ["tests"],
                               "inputs": ["tests/**"], "timeout_seconds": 60})  # fmt: skip
    repo.files = {**FILES, "changesafety.yaml": dump(doc)}
    h = Harness(repo, tmp_path, PytestExecutor())
    h.policy["ignored_docs"] = ["README.md"]
    return h


def run(h, base, head, record=True):
    plan, _ = make_plan(h.repo.path, base, head, h.approval(), h.execs)
    h.store.put_plan(plan)
    return verify(h.repo.path, plan["plan_id"], h.approval(), h.store, h.execs,
                  trust_head=head, record_usage=record)  # fmt: skip


def after(h, edits):
    first = run(h, h.base, h.base)
    assert first["usage"]["status"] == "no_baseline", first
    assert first["usage"]["recorded"]
    h.repo.files.update(edits)
    return run(h, h.base, h.repo.commit(h.base))


def picked(r):
    assert r["usage"]["status"] == "compared", r["usage"]
    return sorted(t.removeprefix("tests/test_").removesuffix(".py") for t in r["usage"]["selected"])


def test_dynamic_import_is_found_and_verdict_unchanged(h):
    r = after(h, {"src/orchard/apples.py": "def pick():\n    return 0\n"})
    assert picked(r) == ["apples"]
    assert r["usage"]["missed_files"] == []
    assert r["usage"]["failing_files"]
    assert (r["usage"]["selected_tests"], r["usage"]["total_tests"]) == (1, 6)
    assert r["verdict"] == "FAIL"
    plain = run(h, h.base, r["head"], record=False)
    assert "usage" not in plain
    assert (plain["verdict"], plain["flags"]) == (r["verdict"], r["flags"])
    assert "Would select 1 of 6 test files" in render_run(r)


def test_shared_fixture_reaches_every_user(h):
    r = after(h, {"src/orchard/pears.py": "def pick():\n    return 2  # same\n"})
    assert picked(r) == ["more_pears", "pears"]


def test_constants_fall_back_to_static_imports(h):
    r = after(h, {"src/orchard/limits.py": "LIMIT = 5\n"})
    assert picked(r) == ["basket"]
    assert r["usage"]["changes"][0]["how"] == "static_fallback"


def test_import_time_calls_follow_the_importer(h):
    r = after(h, {"src/orchard/maker.py": "def make():\n    return 5\n"})
    assert picked(r) == ["table"]


def test_data_files_are_recorded(h):
    assert picked(after(h, {"src/orchard/data.json": "[2]"})) == ["data"]


@pytest.mark.parametrize(
    ("path", "how"),
    [("src/orchard/unused.py", "no_known_users"), ("notes.txt", "unrecorded_file"),
     ("pytest.ini", "config_changed")],
)  # fmt: skip
def test_unknown_changes_select_everything(h, path, how):
    r = after(h, {path: "[pytest]\n" if path == "pytest.ini" else "X = 2\n"})
    assert r["usage"]["all"]
    assert r["usage"]["selected_files"] == 6
    assert r["usage"]["all_reasons"][0]["kind"] == how


def test_docs_select_nothing_and_new_tests_are_selected(h):
    r = after(h, {"README.md": "bye\n"})
    assert picked(r) == []
    h.repo.write("tests/test_new.py", "def test_n():\n    pass\n")
    r2 = run(h, r["head"], h.repo.commit(r["head"]))
    assert r2["usage"]["baseline"]["commit"] == r["head"]
    assert picked(r2) == ["new"]


def test_earlier_failures_and_processes_are_selected(h):
    h.repo.write("tests/test_bad.py", "def test_x():\n    assert 0\n")
    h.repo.write("tests/test_proc.py", "import subprocess\ndef test_x():\n"
                 "    subprocess.run(['true'])\n")  # fmt: skip
    h.base = h.repo.commit(h.base)
    r = after(h, {"src/orchard/data.json": "[2]"})
    assert picked(r) == ["bad", "data", "proc"]


def test_ancestor_recording_is_used_and_damage_is_ignored(h):
    first = run(h, h.base, h.base)
    h.repo.write("src/orchard/data.json", "[2]")
    mid = h.repo.commit(h.base)
    h.repo.write("src/orchard/limits.py", "LIMIT = 9\n")
    head = h.repo.commit(mid)
    r = run(h, mid, head)
    assert r["usage"]["baseline"]["commit"] == h.base
    assert picked(r) == ["basket", "data"]
    for f in h.store.run_dir(first["run_id"]).rglob("usage.json"):
        f.write_text("{}")
    assert run(h, h.base, mid)["usage"]["status"] == "no_baseline"


def test_errors_in_reporting_do_not_fail_the_run(h, monkeypatch):
    monkeypatch.setattr(usage, "report", lambda *a: 1 / 0)
    r = run(h, h.base, h.base)
    assert r["state"] == "FINISHED"
    assert r["usage"]["status"] == "unavailable"
    assert "No recording saved" in render_run(r)


def test_requires_shadow_mode(h):
    h.policy["mode"] = "selected"
    with pytest.raises(InputError):
        run(h, h.base, h.base)


def test_cli_flag(h, tmp_path, capsys):
    approval = tmp_path / "approval.yaml"
    approval.write_text(dump(h.policy))
    common = ["--repo", str(h.repo.path), "--state-dir", str(tmp_path / "s"),
              "--approval", str(approval), "--format", "json"]  # fmt: skip
    assert main(["plan", *common, "--base", h.base, "--head", h.base]) == 0
    plan = json.loads(capsys.readouterr().out)["plan_id"]
    main(["verify", *common, "--local", "--plan", plan, "--trust-head", h.base,
          "--record-usage"])  # fmt: skip
    assert json.loads(capsys.readouterr().out)["usage"]["recorded"] is True


def test_demo_runs():
    demo = Path(__file__).parents[2] / "examples" / "usage_demo.py"
    res = subprocess.run([sys.executable, demo], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr

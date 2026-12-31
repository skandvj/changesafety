"""Per-test selection in local shadow and selected modes."""

from changesafety.executors.pytest_executor import PytestExecutor
from changesafety.executors.runner import verify
from changesafety.planning.planner import make_plan
from tests.harness import Harness
from tests.helpers import dump, manifest

FILES = {
    "src/orchard/__init__.py": "",
    "src/orchard/apples.py": "def pick():\n    return 1\n",
    "src/orchard/pears.py": "def pick():\n    return 2\n",
    "tests/test_apples.py": (
        "from orchard import apples\ndef test_a():\n    assert apples.pick() == 1\n"
    ),
    "tests/test_pears.py": (
        "from orchard import pears\ndef test_p():\n    assert pears.pick() == 2\n"
    ),
}


def _harness(repo, tmp_path):
    doc = manifest(
        full_suite={
            "executor": "pytest",
            "args": ["tests"],
            "inputs": ["tests/**"],
            "timeout_seconds": 60,
        }
    )
    repo.files = {**FILES, "changesafety.yaml": dump(doc)}
    h = Harness(repo, tmp_path, PytestExecutor())
    h.policy["no_checks"] = {"allow_no_diff": True}
    return h


def _run(h, base, head):
    plan, _ = make_plan(h.repo.path, base, head, h.approval(), h.execs)
    h.store.put_plan(plan)
    return verify(h.repo.path, plan["plan_id"], h.approval(), h.store, h.execs, trust_head=head)


def _suite(run):
    return next(t for t in run["tasks"] if t["task_id"] == "@full-suite")


def test_first_run_records_and_later_shadow_run_keeps_the_full_suite(repo, tmp_path):
    h = _harness(repo, tmp_path)
    first = _run(h, h.base, h.base)
    assert first["selection"]["recorded"] is True, first["selection"]
    assert first["selection"]["status"] == "no_baseline"
    h.repo.files["src/orchard/apples.py"] = "def pick():\n    return 0\n"
    head = h.repo.commit(h.base)
    second = _run(h, h.base, head)
    sel = second["selection"]
    assert sel["mode"] == "shadow"
    assert sel["ran"] == "all"
    assert sel["status"] == "compared", sel
    assert _suite(second)["coverage"]["collected"] == 2
    assert any("test_apples.py" in t for t in sel["tests"])
    assert sel["missed_failures"] == []
    assert second["verdict"] == "FAIL"


def test_selected_mode_runs_fewer_tests_after_a_recording(repo, tmp_path):
    h = _harness(repo, tmp_path)
    first = _run(h, h.base, h.base)
    assert first["selection"]["recorded"] is True, first["selection"]
    h.policy["test_selection"] = "selected"
    h.repo.files["src/orchard/apples.py"] = "def pick():\n    return 0\n"
    head = h.repo.commit(h.base)
    second = _run(h, h.base, head)
    sel = second["selection"]
    assert sel["mode"] == "selected"
    assert sel["status"] == "compared", sel
    if sel.get("full"):
        assert sel["ran"] == "all"
        assert _suite(second)["coverage"]["collected"] == 2
    else:
        assert sel["ran"] == "selected"
        assert _suite(second)["coverage"]["collected"] < 2
        assert any("test_apples.py" in c["id"] for c in _suite(second)["cases"])
    assert second["verdict"] == "FAIL"


def test_selected_mode_without_a_recording_runs_everything(repo, tmp_path):
    h = _harness(repo, tmp_path)
    h.policy["test_selection"] = "selected"
    h.repo.files["src/orchard/apples.py"] = "def pick():\n    return 0\n"
    head = h.repo.commit(h.base)
    run = _run(h, h.base, head)
    assert run["selection"]["status"] == "no_baseline"
    assert run["selection"]["ran"] == "all"
    assert _suite(run)["coverage"]["collected"] == 2
    assert run["verdict"] == "FAIL"

"""Tests must run against the checked commit, never another installed copy."""

import json
import sys

import pytest

from changesafety.executors import pytest_executor
from changesafety.executors.contract import Outcome, TaskSpec
from changesafety.executors.pytest_executor import PytestExecutor, normalize, recheck
from tests.harness import Harness
from tests.helpers import dump, manifest

EX = PytestExecutor()


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A directory that behaves like site-packages inside the test subprocess."""
    site = tmp_path / "site"
    site.mkdir()
    boot = f"import sys; sys.path.append({str(site)!r}); " + pytest_executor._BOOT
    monkeypatch.setattr(pytest_executor, "_BOOT", boot)

    def put(name, body="VALUE = 'installed'\n"):
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_text(body)
        return str(site)

    return put


def spec(roots=("src",)):
    return TaskSpec("t", "pytest", EX.version, ("tests",), 30, {}, (), roots)


def execute(tmp_path, files, roots=("src",)):
    work, out = tmp_path / "w", tmp_path / "o"
    out.mkdir()
    for name, body in files.items():
        (work / name).parent.mkdir(parents=True, exist_ok=True)
        (work / name).write_text(body)
    return EX.execute(spec(roots), work, out)


def uses(module, value="checkout"):
    return f"import {module} as m\ndef test_a():\n    assert m.VALUE == {value!r}\n"


@pytest.mark.parametrize("root", ["src", "."])
def test_checkout_wins_over_installed_copy(tmp_path, installed, root):
    installed("orchard/__init__.py")
    prefix = "" if root == "." else root + "/"
    r = execute(tmp_path, {prefix + "orchard/__init__.py": "VALUE = 'checkout'\n",
                           "tests/test_a.py": uses("orchard")}, (root,))  # fmt: skip
    assert r.outcome == Outcome.SUCCESS, r.reason
    assert recheck(spec((root,)), r, tmp_path / "o") is None


def test_broken_checkout_is_not_hidden(tmp_path, installed):
    installed("orchard.py")
    r = execute(tmp_path, {"src/orchard.py": "VALUE = 'broken'\n",
                           "tests/test_a.py": uses("orchard", "installed")})  # fmt: skip
    assert r.outcome == Outcome.TEST_FAILED


def test_every_root_is_importable(tmp_path):
    body = "import apples, pears\ndef test_a():\n    pass\n"
    r = execute(tmp_path, {"one/apples.py": "", "two/pears.py": "", "tests/test_a.py": body},
                ("one", "two"))  # fmt: skip
    assert r.outcome == Outcome.SUCCESS, r.reason


def shadow(site, name="orchard", after=""):
    return (f"import sys, importlib\nsys.path.insert(0, {site!r})\n"
            f"importlib.import_module({name!r})\n{after}def test_a():\n    pass\n")  # fmt: skip


@pytest.mark.parametrize("after", ["", "del sys.modules['orchard']\n"])
def test_foreign_copy_blocks_success(tmp_path, installed, after):
    site = installed("orchard.py")
    r = execute(tmp_path, {"src/orchard.py": "", "tests/test_a.py": shadow(site, after=after)})
    assert r.outcome == Outcome.UNSUPPORTED
    assert "outside the checkout: orchard from" in r.reason


def test_foreign_copy_loaded_without_import_system(tmp_path, installed):
    site = installed("orchard.py")
    body = (
        "import sys, importlib.util\n"
        f"s = importlib.util.spec_from_file_location('orchard', {site + '/orchard.py'!r})\n"
        "sys.modules['orchard'] = importlib.util.module_from_spec(s)\n"
        "def test_a():\n    pass\n"
    )
    r = execute(tmp_path, {"src/orchard.py": "", "tests/test_a.py": body})
    assert r.outcome == Outcome.UNSUPPORTED


def test_module_preloaded_by_pytest_blocks_success(tmp_path):
    r = execute(tmp_path, {"src/pluggy/__init__.py": "",
                           "tests/test_a.py": "def test_a():\n    pass\n"})  # fmt: skip
    assert r.outcome == Outcome.UNSUPPORTED
    assert "pluggy" in r.reason


def test_failure_stays_failure_and_names_foreign_copy(tmp_path, installed):
    site = installed("orchard.py")
    body = shadow(site) + "def test_b():\n    assert 0\n"
    r = execute(tmp_path, {"src/orchard.py": "", "tests/test_a.py": body})
    assert r.outcome == Outcome.TEST_FAILED
    assert "orchard" in r.reason


def test_shared_namespace_package_is_allowed(tmp_path, installed):
    installed("grove/theirs.py", "VALUE = 'installed'\n")
    r = execute(tmp_path, {"src/grove/ours.py": "VALUE = 'checkout'\n",
                           "tests/test_a.py": uses("grove.ours"),
                           "tests/test_b.py": uses("grove.theirs", "installed")})  # fmt: skip
    assert r.outcome == Outcome.SUCCESS, r.reason


def test_installed_package_hiding_namespace_blocks_success(tmp_path, installed):
    installed("grove/__init__.py")
    r = execute(tmp_path, {"src/grove/ours.py": "",
                           "tests/test_a.py": uses("grove", "installed")})  # fmt: skip
    assert r.outcome == Outcome.UNSUPPORTED


def test_stand_in_module_is_allowed(tmp_path):
    body = ("import sys, types\ndef test_a():\n"
            "    sys.modules['orchard'] = types.ModuleType('orchard')\n")  # fmt: skip
    assert execute(tmp_path, {"src/orchard.py": "", "tests/test_a.py": body}).outcome == "SUCCESS"


def test_root_outside_checkout_is_refused(tmp_path):
    r = execute(tmp_path, {"tests/test_a.py": "def test_a():\n    pass\n"}, ("../site",))
    assert r.outcome == Outcome.UNSUPPORTED


def test_success_needs_matching_import_evidence():
    events = [
        {"event": "collected", "ids": ["t"]},
        {"event": "report", "id": "t", "path": "t.py", "when": "call", "outcome": "passed",
         "xfail": False, "detail": ""},
        {"event": "finish", "exitstatus": 0},
    ]  # fmt: skip
    assert normalize(0, events, (), ("src",))[0] == Outcome.UNSUPPORTED
    events.append({"event": "imports", "roots": [], "foreign": []})
    assert normalize(0, events, (), ("src",))[0] == Outcome.UNSUPPORTED
    events[-1]["roots"] = ["src"]
    assert normalize(0, events, (), ("src",))[0] == Outcome.SUCCESS


def test_recheck_rejects_foreign_copy(tmp_path):
    r = execute(tmp_path, {"src/orchard.py": "VALUE = 'checkout'\n",
                           "tests/test_a.py": uses("orchard")})  # fmt: skip
    log = tmp_path / "o" / "events.jsonl"
    events = [json.loads(line) for line in log.read_text().splitlines()]
    next(e for e in events if e["event"] == "imports")["foreign"] = [
        {"module": "orchard", "origin": sys.prefix}
    ]
    log.write_text("".join(json.dumps(e) + "\n" for e in events))
    assert recheck(spec(), r, tmp_path / "o")


def test_plan_carries_roots_to_every_task(repo, tmp_path):
    doc = manifest(full_suite={"executor": "pytest", "args": ["tests"],
                               "inputs": ["tests/**"], "timeout_seconds": 30})  # fmt: skip
    repo.write("changesafety.yaml", dump(doc))
    repo.write("src/orchard.py", "VALUE = 'checkout'\n")
    repo.write("tests/test_app.py", uses("orchard"))
    h = Harness(repo, tmp_path, EX)
    repo.append("src/orchard.py")
    assert [t["source_roots"] for t in h.plan()["tasks"]] == [["src"], ["src"]]
    run = h.run()
    assert run["verdict"] == "PASS", run["flags"]

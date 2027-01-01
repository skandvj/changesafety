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


def test_import_time_registration_change_keeps_later_failing_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "",
        "src/orchard/registry.py": (
            "READY = {}\ndef register(name):\n    READY[name] = True\nregister('sha1')\n"
        ),
        "tests/test_first.py": (
            "from orchard.registry import READY\ndef test_first():\n    assert READY['sha1']\n"
        ),
        "tests/test_later.py": (
            "from orchard.registry import READY\ndef test_later():\n    assert READY['sha1']\n"
        ),
    }
    doc = manifest(
        full_suite={
            "executor": "pytest",
            "args": ["tests"],
            "inputs": ["tests/**"],
            "timeout_seconds": 60,
        }
    )
    repo.files = {**files, "changesafety.yaml": dump(doc)}
    h = Harness(repo, tmp_path, PytestExecutor())
    h.policy["no_checks"] = {"allow_no_diff": True}
    first = _run(h, h.base, h.base)
    assert first["selection"]["recorded"] is True, first["selection"]
    h.repo.files["src/orchard/registry.py"] = "READY = {}\n"
    head = h.repo.commit(h.base)
    second = _run(h, h.base, head)
    sel = second["selection"]
    assert sel["status"] == "compared", sel
    assert sel["missed_failures"] == [], sel
    assert second["verdict"] == "FAIL"


def _record_then_break(repo, tmp_path, files, path, new):
    doc = manifest(
        full_suite={
            "executor": "pytest",
            "args": ["tests"],
            "inputs": ["tests/**"],
            "timeout_seconds": 60,
        }
    )
    repo.files = {**files, "changesafety.yaml": dump(doc)}
    h = Harness(repo, tmp_path, PytestExecutor())
    h.policy["no_checks"] = {"allow_no_diff": True}
    first = _run(h, h.base, h.base)
    assert first["selection"]["recorded"] is True, first["selection"]
    h.repo.files[path] = new
    head = h.repo.commit(h.base)
    second = _run(h, h.base, head)
    sel = second["selection"]
    assert sel["status"] == "compared", sel
    assert sel["missed_failures"] == [], sel
    assert second["verdict"] == "FAIL"
    return sel


def test_cached_template_read_keeps_later_failing_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "",
        "src/orchard/render.py": (
            "import os\n"
            "_CACHE = {}\n"
            "def render(name):\n"
            "    path = os.path.join(os.path.dirname(__file__), name)\n"
            "    if path not in _CACHE:\n"
            "        with open(path) as f:\n"
            "            _CACHE[path] = f.read()\n"
            "    return _CACHE[path]\n"
        ),
        "src/orchard/msg.html": "hello\n",
        "tests/test_a_first.py": (
            "from orchard.render import render\n"
            "def test_first():\n    assert 'hello' in render('msg.html')\n"
        ),
        "tests/test_z_later.py": (
            "from orchard.render import render\n"
            "def test_later():\n    assert 'hello' in render('msg.html')\n"
        ),
    }
    sel = _record_then_break(repo, tmp_path, files, "src/orchard/msg.html", "bye\n")
    assert any("test_z_later.py" in t for t in sel["tests"]), sel


def test_cached_wrapper_keeps_later_failing_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "",
        "src/orchard/media.py": (
            "import functools\n"
            "class Media:\n"
            "    @staticmethod\n"
            "    def parse(s):\n"
            "        return s.lower()\n"
            "_parse = functools.lru_cache(Media.parse)\n"
            "def quality(s):\n"
            "    return _parse(s)\n"
        ),
        "tests/test_a_first.py": (
            "from orchard.media import quality\ndef test_first():\n    assert quality('A') == 'a'\n"
        ),
        "tests/test_z_later.py": (
            "from orchard.media import quality\ndef test_later():\n    assert quality('A') == 'a'\n"
        ),
    }
    new = files["src/orchard/media.py"].replace("return s.lower()", "return s.upper()")
    sel = _record_then_break(repo, tmp_path, files, "src/orchard/media.py", new)
    assert any("test_z_later.py" in t for t in sel["tests"]), sel


def test_killed_child_process_keeps_failing_server_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "",
        "src/orchard/app.py": "def handle():\n    return 'ok'\n",
        "tests/test_server.py": (
            "import signal, subprocess, sys\n"
            "def test_server():\n"
            "    p = subprocess.Popen(\n"
            "        [sys.executable, '-c',\n"
            "         'from orchard.app import handle; import time; '\n"
            "         'print(handle(), flush=True); time.sleep(30)'],\n"
            "        stdout=subprocess.PIPE, text=True)\n"
            "    line = p.stdout.readline()\n"
            "    p.send_signal(signal.SIGTERM)\n"
            "    p.wait()\n"
            "    assert line.strip() == 'ok'\n"
        ),
        "tests/test_other.py": "def test_other():\n    assert True\n",
    }
    sel = _record_then_break(
        repo, tmp_path, files, "src/orchard/app.py", "def handle():\n    return 'no'\n"
    )
    assert any("test_server.py" in t for t in sel["tests"]), sel


def test_destructor_knock_on_keeps_later_failing_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "",
        "src/orchard/stream.py": (
            "HOLD = []\n"
            "FAILED = []\n"
            "class Stream:\n"
            "    def __init__(self):\n"
            "        self.closed = False\n"
            "    def close(self):\n"
            "        self.closed = True\n"
            "    def __del__(self):\n"
            "        if not self.closed:\n"
            "            FAILED.append(1)\n"
            "def open_stream():\n"
            "    s = Stream()\n"
            "    HOLD.append(s)\n"
            "    return s\n"
        ),
        "tests/test_a_leak.py": (
            "from orchard.stream import open_stream\n"
            "def test_leak():\n"
            "    s = open_stream()\n"
            "    s.close()\n"
            "    assert s.closed\n"
        ),
        "tests/test_z_later.py": (
            "import gc\n"
            "from orchard.stream import FAILED, HOLD\n"
            "def test_later():\n"
            "    HOLD.clear()\n"
            "    gc.collect()\n"
            "    assert FAILED == []\n"
        ),
    }
    new = files["src/orchard/stream.py"].replace("self.closed = True", "pass")
    sel = _record_then_break(repo, tmp_path, files, "src/orchard/stream.py", new)
    assert any("test_z_later.py" in t for t in sel["tests"]), sel


def test_session_fixture_change_keeps_later_failing_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "STATE = {}\n",
        "tests/conftest.py": (
            "import pytest\n"
            "import orchard\n"
            "@pytest.fixture(scope='session')\n"
            "def boot():\n"
            "    orchard.STATE['ready'] = True\n"
            "    return orchard.STATE\n"
        ),
        "tests/test_a_boot.py": ("def test_boot(boot):\n    assert boot['ready']\n"),
        "tests/test_z_later.py": (
            "import orchard\ndef test_later():\n    assert orchard.STATE.get('ready')\n"
        ),
    }
    new = files["tests/conftest.py"].replace(
        "orchard.STATE['ready'] = True", "orchard.STATE['ready'] = False"
    )
    sel = _record_then_break(repo, tmp_path, files, "tests/conftest.py", new)
    assert any("test_z_later.py" in t for t in sel["tests"]), sel


def test_broken_package_import_keeps_collection_failures(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "from orchard import build\n",
        "src/orchard/build.py": "def formula():\n    return 1\n",
        "src/orchard/use.py": (
            "from orchard.build import formula\ndef run():\n    return formula()\n"
        ),
        "tests/test_a.py": ("from orchard.use import run\ndef test_a():\n    assert run() == 1\n"),
        "tests/test_b.py": ("from orchard.use import run\ndef test_b():\n    assert run() == 1\n"),
        "tests/test_smoke.py": (
            "def test_smoke():\n    import orchard\n    assert orchard.build.formula() == 1\n"
        ),
    }
    doc = manifest(
        full_suite={
            "executor": "pytest",
            "args": ["tests"],
            "inputs": ["tests/**"],
            "timeout_seconds": 60,
        }
    )
    repo.files = {**files, "changesafety.yaml": dump(doc)}
    h = Harness(repo, tmp_path, PytestExecutor())
    h.policy["no_checks"] = {"allow_no_diff": True}
    first = _run(h, h.base, h.base)
    assert first["selection"]["recorded"] is True, first["selection"]
    h.repo.files["src/orchard/__init__.py"] = ""
    head = h.repo.commit(h.base)
    second = _run(h, h.base, head)
    sel = second["selection"]
    assert sel["status"] == "compared", sel
    assert sel["missed_failures"] == [], sel
    assert any("test_a.py" in t for t in sel["tests"]), sel
    assert any("test_b.py" in t for t in sel["tests"]), sel
    assert second["verdict"] in {"FAIL", "INCONCLUSIVE"}


def test_signature_change_keeps_api_inspection_tests(repo, tmp_path):
    files = {
        "src/orchard/__init__.py": "",
        "src/orchard/api.py": "def pick(n=1):\n    return n\n",
        "tests/test_api.py": (
            "import inspect\n"
            "from orchard.api import pick\n"
            "def test_public():\n"
            "    assert inspect.signature(pick).parameters['n'].default == 1\n"
        ),
        "tests/test_other.py": "def test_other():\n    assert True\n",
    }
    sel = _record_then_break(
        repo, tmp_path, files, "src/orchard/api.py", "def pick(n=2):\n    return n\n"
    )
    assert any("test_api.py" in t for t in sel["tests"]), sel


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

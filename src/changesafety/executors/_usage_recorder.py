"""Optional pytest plugin that records which checkout files each test file uses.

A failure inside this plugin discards the recording and never affects tests.
"""

import contextlib
import functools
import json
import os
import sys

import pytest

_OUT = os.environ["CHANGESAFETY_USAGE"]
_ROOT = os.path.realpath(os.environ["CHANGESAFETY_ROOT"]) + os.sep
_mon = sys.monitoring
_E = _mon.events
_TOOL = 4
_CO_OPTIMIZED = 0x1
_SPAWN = frozenset({"subprocess.Popen", "os.system", "os.posix_spawn", "os.fork", "os.exec",
                    "os.spawn", "_posixsubprocess.fork_exec"})  # fmt: skip


class _Use:
    def __init__(self):
        self.files = set()
        self.spawned = False
        self.shared = set()  # ids of shared fixtures this depends on


_global = _Use()
_cur = _global
_tests = {}  # test file -> _Use
_counts = {}
_failed = set()
_shared = {}  # id(fixturedef) -> (fixturedef, _Use)
_imports = {}  # importing file -> files whose code ran while it was imported
_loaded = set()
_names = {}
_broken = []
_on = False
_deferred = False


def _rel(name):
    try:
        return _names[name]
    except KeyError:
        pass
    rel = None
    if isinstance(name, str) and os.path.isabs(name):
        full = os.path.realpath(name)
        if full.startswith(_ROOT) and "__pycache__" not in full:
            rel = full[len(_ROOT) :].replace(os.sep, "/")
    _names[name] = rel
    return rel


def _importer(frame):
    """The checkout module whose top level is running below `frame`, if any."""
    while frame is not None:
        code = frame.f_code
        if code.co_name == "<module>":
            return _rel(code.co_filename)
        frame = frame.f_back
    return None


def _note(rel, frame):
    global _deferred
    owner = _importer(frame)
    if owner is None:
        _cur.files.add(rel)
        return
    _deferred = True
    if owner != rel:
        _imports.setdefault(owner, set()).add(rel)


def _start(code, offset):
    rel = _rel(code.co_filename)
    if rel is None:
        return _mon.DISABLE
    if code.co_name == "<module>":
        _loaded.add(rel)
        _mon.set_local_events(_TOOL, code, _E.PY_RETURN)
        return _mon.DISABLE
    if code.co_flags & _CO_OPTIMIZED:  # class bodies run once, at import
        _note(rel, sys._getframe(2))
    return _mon.DISABLE


def _imported(code, offset, value):
    global _deferred
    if _deferred:  # code first seen during an import must be seen again afterwards
        _deferred = False
        _mon.restart_events()


def _audit(event, args):
    if not _on:
        return
    try:
        if event == "open":
            name = args[0]
            if isinstance(name, str) and not name.endswith((".py", ".pyc")):
                rel = _rel(name if os.path.isabs(name) else os.path.join(os.getcwd(), name))
                if rel is not None and rel not in _cur.files and os.path.isfile(_ROOT + rel):
                    frame = sys._getframe(1)
                    while frame is not None and _rel(frame.f_code.co_filename) is None:
                        frame = frame.f_back
                    if frame is not None:  # opened on behalf of checkout code
                        _note(rel, frame)
        elif event in _SPAWN:
            _cur.spawned = True
    except Exception as exc:
        _broken.append(repr(exc))


def _switch(use):
    global _cur
    old, _cur = _cur, use
    if old is not use:
        _mon.restart_events()
    return old


def _guard(fn):
    @functools.wraps(fn)
    def inner(*a, **k):
        if _broken:
            return None
        try:
            return fn(*a, **k)
        except Exception as exc:
            _broken.append(repr(exc))
            return None

    return inner


@contextlib.contextmanager
def _within(use):
    old = _switch(use) if use is not None and not _broken else None
    try:
        yield
    finally:
        if old is not None:
            _switch(old)


def _file(node):
    return _rel(str(node.path))


@_guard
def _test_use(node):
    f = _file(node)
    return _tests.setdefault(f, _Use()) if f else None


def pytest_configure(config):
    global _on
    try:
        _mon.use_tool_id(_TOOL, "changesafety")
        _mon.register_callback(_TOOL, _E.PY_START, _start)
        _mon.register_callback(_TOOL, _E.PY_RESUME, _start)
        _mon.register_callback(_TOOL, _E.PY_RETURN, _imported)
        _mon.set_events(_TOOL, _E.PY_START | _E.PY_RESUME)
        sys.addaudithook(_audit)
        _on = True
    except Exception as exc:
        _broken.append(repr(exc))


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    with _within(_test_use(collector) if isinstance(collector, pytest.File) else None):
        return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    use = _test_use(item)
    if use is not None:
        f = _file(item)
        _counts[f] = _counts.get(f, 0) + 1
    with _within(use):
        return (yield)


@_guard
def _shared_use(fixturedef):
    if fixturedef.scope == "function":
        return None
    return _shared.setdefault(id(fixturedef), (fixturedef, _Use()))[1]


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):
    with _within(_shared_use(fixturedef)):
        return (yield)


@_guard
def _link(item):
    use = _test_use(item)
    request = getattr(item, "_request", None)
    if use is None or request is None or request is False:
        return
    for d in request._fixture_defs.values():
        if id(d) in _shared:
            use.shared.add(id(d))


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    try:
        return (yield)
    finally:
        _link(item)


def pytest_runtest_logreport(report):
    if report.failed:
        _failed.add(report.nodeid.split("::")[0])


def _closure(use):
    files, spawned, seen, todo = set(use.files), use.spawned, set(), list(use.shared)
    while todo:
        k = todo.pop()
        if k in seen:
            continue
        seen.add(k)
        s = _shared[k][1]
        files |= s.files
        spawned = spawned or s.spawned
        todo += s.shared
    return files, spawned


def _document():
    # A shared fixture whose users are unknown applies to every test file.
    known = set().union(*(u.shared for u in _tests.values()))
    for k, (_, s) in _shared.items():
        if k not in known:
            _global.files |= s.files
    tests = {}
    for f in sorted(_counts):
        files, spawned = _closure(_tests[f])
        tests[f] = {"tests": _counts[f], "uses": sorted(files - {f}), "spawned": spawned,
                    "failed": f in _failed}  # fmt: skip
    return {
        "tests": tests,
        "global": sorted(_global.files),
        "imports": {k: sorted(v) for k, v in sorted(_imports.items())},
        "loaded": sorted(_loaded),
    }


def pytest_unconfigure(config):
    global _on
    if _on:
        _on = False
        with contextlib.suppress(Exception):
            _mon.set_events(_TOOL, 0)
            _mon.free_tool_id(_TOOL)
    doc = _guard(_document)()
    if doc is not None and not _broken:
        with contextlib.suppress(OSError), open(_OUT, "w", encoding="utf-8") as f:
            json.dump(doc, f)

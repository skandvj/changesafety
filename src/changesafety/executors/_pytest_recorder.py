"""pytest plugin loaded inside the test subprocess. Writes one JSON event per line.

It also puts the checkout's source roots first on the import path and records
any module of the same name that was loaded from somewhere else.
"""

import json
import os
import sys
from pathlib import Path

_OUT = os.environ["CHANGESAFETY_EVENTS"]
_ROOT = Path(os.environ["CHANGESAFETY_ROOT"]).resolve()
_paths: dict[str, str] = {}


def _emit(**event):
    with open(_OUT, "a", encoding="utf-8") as f:
        f.write(json.dumps(event) + "\n")


def _rel(path):
    try:
        return Path(path).resolve().relative_to(_ROOT).as_posix()
    except ValueError:
        return ""


with open(os.environ["CHANGESAFETY_SOURCES"], encoding="utf-8") as _f:
    _SOURCES = json.load(_f)
_LOCAL = frozenset(_SOURCES["modules"])
_NAMESPACES = frozenset(_SOURCES["namespaces"])
_foreign = {}
_seen = {}


def _outside(origin):
    if origin in ("built-in", "frozen"):
        return True
    return not _rel(origin)


def _observe(name, origin, locations):
    """Note a module that the checkout defines but that came from elsewhere."""
    if name in _foreign:
        return
    if isinstance(origin, str) and origin:
        if _outside(origin):
            _foreign[name] = origin
    elif name in _LOCAL and locations is not None:
        # A namespace package is standing in for a module the checkout defines.
        where = [str(p) for p in locations]
        if not any(_rel(p) for p in where):
            _foreign[name] = where[0] if where else "namespace package"


def _scan():
    for name in (_LOCAL | _NAMESPACES) & sys.modules.keys():
        mod = sys.modules.get(name)
        if mod is None or _seen.get(name) is mod:
            continue
        _seen[name] = mod
        try:
            d = vars(mod)  # avoids module-level __getattr__
            spec = d.get("__spec__")
            origin = getattr(spec, "origin", None) or d.get("__file__")
            if origin is None and spec is None:
                continue  # a stand-in object placed by the tests themselves
            _observe(name, origin, getattr(spec, "submodule_search_locations", None))
        except Exception:
            _foreign.setdefault(name, "unreadable module")


class _Watcher:
    """Observes imports as they happen, including modules later removed."""

    busy = False

    def find_spec(self, name, path=None, target=None):
        if self.busy or (name not in _LOCAL and name not in _NAMESPACES):
            return None
        self.busy = True
        try:
            finders = list(sys.meta_path)
            for finder in finders[finders.index(self) + 1 :]:
                find = getattr(finder, "find_spec", None)
                spec = find(name, path, target) if find else None
                if spec is not None:
                    _observe(name, spec.origin, spec.submodule_search_locations)
                    return spec
            return None
        finally:
            self.busy = False


sys.path[1:1] = [str(_ROOT / r) for r in _SOURCES["roots"]]
if _LOCAL:
    sys.meta_path.insert(0, _Watcher())


def _detail(report):
    lr = report.longrepr
    if isinstance(lr, tuple) and len(lr) == 3:
        return str(lr[2])[:2000]
    return str(lr)[-2000:] if lr else ""


def pytest_collection_finish(session):
    _scan()
    for item in session.items:
        _paths[item.nodeid] = _rel(item.path)
    _emit(event="collected", ids=[i.nodeid for i in session.items])


def pytest_collectreport(report):
    if report.failed or report.skipped:
        _emit(event="collect", id=report.nodeid, path=report.nodeid.split("::")[0],
              outcome=report.outcome, detail=_detail(report))  # fmt: skip


def pytest_runtest_logreport(report):
    xfail = hasattr(report, "wasxfail")
    if report.when == "call" or report.outcome != "passed":
        _emit(event="report", id=report.nodeid, path=_paths.get(report.nodeid, ""),
              when=report.when, outcome=report.outcome, xfail=xfail,
              detail="" if report.passed else _detail(report))  # fmt: skip


def pytest_sessionfinish(session, exitstatus):
    _scan()
    _emit(event="imports", roots=_SOURCES["roots"],
          foreign=[{"module": n, "origin": _foreign[n]} for n in sorted(_foreign)])  # fmt: skip
    _emit(event="finish", exitstatus=int(exitstatus))

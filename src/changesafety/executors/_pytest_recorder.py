"""pytest plugin loaded inside the test subprocess. Writes one JSON event per line."""

import json
import os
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


def _detail(report):
    lr = report.longrepr
    if isinstance(lr, tuple) and len(lr) == 3:
        return str(lr[2])[:2000]
    return str(lr)[-2000:] if lr else ""


def pytest_collection_finish(session):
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
    _emit(event="finish", exitstatus=int(exitstatus))

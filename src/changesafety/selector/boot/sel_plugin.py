"""pytest plugin that splits the recording by test and shared fixture."""
import glob
import gzip
import json
import os
import shutil
import time

import pytest
import sel_core as C

tests = {}
order = []
setup = {}


def _file(node):
    return C.rel(os.path.realpath(str(node.path))) or node.nodeid.split("::")[0]


def _fkey(d):
    return f"<fx>{d.baseid}::{d.argname}"


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    if not isinstance(collector, pytest.File):
        return (yield)
    old = C.switch(C.ctx("<col>" + _file(collector)))
    try:
        return (yield)
    finally:
        C.switch(old)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    c = C.ctx(item.nodeid)
    f = _file(item)
    c.links.add("<col>" + f)
    info = getattr(item, "_fixtureinfo", None)
    if info is not None:
        for name in getattr(item, "fixturenames", ()):
            defs = info.name2fixturedefs.get(name)
            if defs and defs[-1].scope != "function":
                c.links.add(_fkey(defs[-1]))
    old = C.switch(c)
    t = time.perf_counter()
    try:
        return (yield)
    finally:
        C.switch(old)
        rec = tests.setdefault(item.nodeid, {"o": "passed"})
        rec["f"] = f
        rec["t"] = round(time.perf_counter() - t, 5)
        order.append(item.nodeid)


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):
    if fixturedef.scope == "function":
        return (yield)
    k = _fkey(fixturedef)
    C.cur.links.add(k)
    old = C.switch(C.ctx(k))
    t = time.perf_counter()
    try:
        return (yield)
    finally:
        C.switch(old)
        setup[k] = round(setup.get(k, 0) + time.perf_counter() - t, 5)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    try:
        return (yield)
    finally:
        req = getattr(item, "_request", None)
        for d in (getattr(req, "_fixture_defs", None) or {}).values():
            if d.scope != "function":
                C.cur.links.add(_fkey(d))


def pytest_runtest_logreport(report):
    if report.outcome != "passed":
        rec = tests.setdefault(report.nodeid, {"o": "passed"})
        if rec["o"] != "failed":
            rec["o"] = report.outcome


def pytest_unconfigure(config):
    C.disable()
    for fn in glob.glob(os.path.join(os.environ.get("SEL_KIDS", "/nonexistent"), "*.json")):
        try:
            d = json.load(open(fn))
        except ValueError:
            continue
        c = C.glob if d["ctx"] == "<global>" else C.ctx(d["ctx"])
        c.code.update(d["code"])
        c.reads.update(d["reads"])
        c.lists.update(d["lists"])
        C.loaded.update(d["loaded"])
    shutil.rmtree(os.environ.get("SEL_KIDS", "/nonexistent"), ignore_errors=True)
    # intern strings to keep recordings small
    table, index = [], {}

    def ix(xs):
        out = []
        for x in xs:
            i = index.get(x)
            if i is None:
                i = index[x] = len(table)
                table.append(x)
            out.append(i)
        return out

    def pk(c):
        d = {k: ix(sorted(getattr(c, k))) for k in ("code", "reads", "lists") if getattr(c, k)}
        for k in ("after", "links", "opaque"):
            v = getattr(c, k)
            if k == "links":
                v = {x for x in v if x in C.ctxs and (C.ctxs[x].code or C.ctxs[x].reads or C.ctxs[x].links or C.ctxs[x].lists)}
            if v:
                d[k] = sorted(v)
        if c.spawn:
            d["spawn"] = c.spawn
        return d

    doc = {
        "v": 1,
        "tests": {n: tests[n] for n in order},
        "ctx": {k: pk(c) for k, c in C.ctxs.items()},
        "global": pk(C.glob),
        "imports": {m: {str(l): ix(sorted(s)) for l, s in ls.items()} for m, ls in C.imports.items()},
        "loaded": sorted(C.loaded),
        "edges": sorted(C.edges),
        "errors": C.errors,
        "setup": setup,
    }
    doc["table"] = table
    with gzip.open(os.environ["SEL_OUT"], "wt", compresslevel=3) as f:
        json.dump(doc, f)

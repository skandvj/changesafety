"""Synthetic measurements. Usage: python -m benchmarks.run > benchmarks/results/bench.json"""

import json
import os
import platform
import random
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))

from changesafety.analysis.manifest import parse_manifest
from changesafety.analysis.pipeline import run_analysis
from changesafety.analysis.resolve import build_snapshot
from changesafety.executors.pytest_executor import default_executors
from changesafety.executors.runner import verify
from changesafety.graph.impact import ImpactGraph
from changesafety.planning.planner import approval_template, build_plan
from changesafety.policy.approval import parse_approval
from changesafety.storage.local import LocalStore
from tests.e2e.test_polyglot import EXPECTED, apply
from tests.helpers import (
    Repo,
    checks,
    components,
    dump,
    gap_kinds,
    gh,
    greenhouse_files,
    manifest,
    modules,
    polyglot_files,
)  # fmt: skip

REPS = 5


def timed(fn, reps=REPS):
    fn()  # warm-up
    samples = []
    for _ in range(reps):
        t = time.perf_counter()
        fn()
        samples.append(round((time.perf_counter() - t) * 1000, 2))
    return {"median_ms": statistics.median(samples), "samples_ms": samples}


def synth(n, fanout=3, k=20):
    rnd = random.Random(0)
    doc = manifest({f"c{i}": [f"src/p{i}/**"] for i in range(k)})
    files = {"changesafety.yaml": dump(doc)}
    files |= {f"src/p{i}/__init__.py": "" for i in range(k)}
    names = [f"p{i % k}.m{i}" for i in range(n)]
    for i, nm in enumerate(names):
        imps = "".join(f"import {names[rnd.randrange(i)]}\n" for _ in range(fanout)) if i else ""
        files["src/" + nm.replace(".", "/") + ".py"] = "import os\n" + imps
    return files, doc


def scale(n, tmp):
    r = Repo(tmp / f"s{n}")
    r.files, doc = synth(n)
    a = r.commit()
    r.append("src/p0/m0.py")
    b = r.commit(a)
    an = run_analysis(r.path, a, b)
    m = parse_manifest(dump(doc).encode())
    from changesafety.git.adapter import GitRepo

    tree = an.head.tree
    blobs = GitRepo(r.path).read_blobs(tree.values())
    g = ImpactGraph()
    for e in an.head.snapshot.edges:
        g.add_import(e.source, e.target, "head")
    appr = parse_approval(dump(approval_template(an)).encode())
    ex = default_executors()
    ids = {build_plan(run_analysis(r.path, a, b), appr, ex)["plan_id"] for _ in range(3)}
    return {
        "modules": n, "edges": len(an.head.snapshot.edges),
        "affected": len(an.report["affected_modules"]),
        "graph_build": timed(lambda: build_snapshot(m, tree, blobs)),
        "traversal": timed(lambda: g.propagate({"src/p0/m0.py": "x"}, {})),
        "analysis_end_to_end": timed(lambda: run_analysis(r.path, a, b), 3),
        "plan_only": timed(lambda: build_plan(an, appr, ex)),
        "distinct_plan_ids_in_3_runs": len(ids),
    }  # fmt: skip


def fixtures(tmp):
    rows = []
    for name, sc in sorted(EXPECTED.items()):
        r = Repo(tmp / name)
        r.files = polyglot_files()
        rep = r.analyze(*apply(r, sc))
        actual = {"artifacts": modules(rep), "components": components(rep),
                  "checks": checks(rep), "gaps": gap_kinds(rep)}  # fmt: skip
        rows.append({"scenario": name, "match": all(actual[k] == set(sc[k]) for k in actual),
                     "actual": {k: sorted(v) for k, v in actual.items()}})  # fmt: skip
    return rows


def topo(kind):
    """Ten components, each one module with one check. Returns files, edit, expected."""
    names = [f"m{i}" for i in range(10)]
    deps = {n: [] for n in names}
    if kind == "sparse":
        deps["m1"] = ["m0"]
        expect = {"m0", "m1"}
    elif kind == "diamond":
        deps |= {"m1": ["m0"], "m2": ["m0"], "m3": ["m1", "m2"]}
        expect = {"m0", "m1", "m2", "m3"}
    elif kind == "dense":
        deps = {n: names[:i] for i, n in enumerate(names)}
        expect = set(names)
    elif kind == "hidden_runtime":
        expect = {"m0", "m5"}  # m5 reads m0's output through a channel imports can't show
    else:
        expect = set()
    doc = manifest({n: [f"src/{n}.py"] for n in names}, shared_inputs=[{"paths": ["shared.cfg"]}])
    files = {f"src/{n}.py": "".join(f"import {d}\n" for d in deps[n]) for n in names}
    files |= {f"tests/test_{n}.py": "" for n in names} | {"shared.cfg": ""}
    edit = "src/m0.py"
    if kind == "test_only":
        edit, expect = "tests/test_m3.py", {"m3"}
    if kind == "shared_config":
        edit, expect = "shared.cfg", set(names)
    if kind == "unknown_import":
        files["src/m9.py"] = "import mystery\n"
        expect = {"m0"}
    files["changesafety.yaml"] = dump(doc)
    return files, edit, {f"{n}-check" for n in expect}


def selectivity(tmp):
    rows = []
    for kind in ("sparse", "diamond", "dense", "test_only", "shared_config", "unknown_import",
                 "hidden_runtime"):  # fmt: skip
        r = Repo(tmp / f"t_{kind}")
        r.files, edit, expect = topo(kind)
        a = r.commit()
        r.append(edit, "\n")
        an = run_analysis(r.path, a, r.commit(a))
        appr = parse_approval(dump({**approval_template(an), "mode": "selected"}).encode())
        plan = build_plan(an, appr, default_executors())
        got = {t["id"] for t in plan["tasks"]}
        rows.append(
            {
                "topology": kind,
                "selected": len(got),
                "total": 10,
                "expected": len(expect),
                "false_exclusions": sorted(expect - got),
                "over_selected": sorted(got - expect),
                "residual_gaps": len(plan["residual_gaps"]),
            }
        )
    return rows


def execution(tmp):
    r = Repo(tmp / "exec")
    r.files = greenhouse_files()
    a = r.commit()
    r.append(gh("soil"))
    b = r.commit(a)
    an = run_analysis(r.path, a, b)
    appr = parse_approval(dump(approval_template(an)).encode())
    ex = default_executors()
    plan = build_plan(an, appr, ex)
    store = LocalStore(tmp / "state")
    store.put_plan(plan)
    run = verify(r.path, plan["plan_id"], appr, store, ex, trust_head=b)
    return {"verdict": run["verdict"], "duration_ms": run["duration_ms"], "shadow": run["shadow"],
            "tasks_ms": {t["task_id"]: t["duration_ms"] for t in run["tasks"]}}  # fmt: skip


def main():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        out = {
            "synthetic": True,
            "environment": {
                "python": platform.python_version(),
                "platform": platform.platform(),
                "cpus": os.cpu_count(),
                "git": subprocess.check_output(["git", "--version"], text=True).strip(),
            },
            "scale": [scale(n, tmp) for n in (200, 1000, 3000)],
            "fixtures": fixtures(tmp),
            "selectivity": selectivity(tmp),
            "execution": execution(tmp),
        }
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out["peak_rss_mb"] = round(peak / (1e6 if sys.platform == "darwin" else 1e3), 1)
    json.dump(out, sys.stdout, indent=1)


if __name__ == "__main__":
    main()

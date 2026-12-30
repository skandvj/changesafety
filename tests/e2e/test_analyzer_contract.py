"""One contract suite run against the Python adapter and a synthetic adapter."""

import ast
from pathlib import Path

import pytest

from changesafety.analysis.analyzers import AnalysisContext, AnalyzerRegistry
from changesafety.analysis.manifest import parse_manifest
from changesafety.analysis.ownership import owners
from changesafety.analysis.paths import under
from changesafety.analysis.python_adapter import PythonAnalyzer
from changesafety.errors import ConfigError, ToolError
from changesafety.git.adapter import TreeEntry
from changesafety.graph.model import ArtifactNode, Edge, Gap, Snapshot
from changesafety.limits import DEFAULT_LIMITS
from tests.helpers import dump, gap_kinds, manifest, modules


class ToyAnalyzer:
    """Understands files whose lines read `needs <name>`."""

    name = "toy"
    version = "0.1"
    languages = frozenset({"toy"})

    def select(self, ctx):
        return [e for p, e in sorted(ctx.tree.items())
                if p.endswith(".toy") and any(under(r, p) for r in ctx.config.roots)]  # fmt: skip

    def analyze(self, ctx, blobs):
        files = {Path(e.path).stem: e for e in self.select(ctx)}
        nodes = [ArtifactNode(e.path, n, False, e.oid, True, owners(ctx.manifest, e.path))
                 for n, e in files.items()]  # fmt: skip
        edges, gaps = [], []
        for e in files.values():
            for i, line in enumerate(blobs[e.oid].decode().splitlines(), 1):
                if line.startswith("needs "):
                    target = files.get(line[6:])
                    if target:
                        edges.append(Edge(e.path, target.path, "needs", i, line,
                                          relation="DEPENDS_ON"))  # fmt: skip
                    else:
                        gaps.append(Gap("unresolved_import", e.path, i, line))
        return Snapshot(tuple(sorted(nodes)), tuple(sorted(edges)), (), tuple(sorted(gaps)))


CASES = {
    "python": (PythonAnalyzer(), ".py", "import {}\n"),
    "toy": (ToyAnalyzer(), ".toy", "needs {}\n"),
}


def v2(analyzers, **extra):
    doc = manifest({"app": ["**"]})
    del doc["python_roots"]
    return {**doc, "version": 2, "analyzers": analyzers, **extra}


@pytest.fixture(params=sorted(CASES))
def case(request):
    return CASES[request.param]


def run(case, files):
    a, ext, fmt = case
    m = parse_manifest(dump(v2({a.name: {"roots": ["src"]}})).encode())
    tree, blobs = {}, {}
    for n, deps in files.items():
        i = n
        data = "".join(fmt.format(d) for d in deps).encode()
        blobs[str(i)] = data
        tree[f"src/{n}{ext}"] = TreeEntry(f"src/{n}{ext}", "100644", str(i), len(data))
    ctx = AnalysisContext(m, m.analyzers[a.name], tree, DEFAULT_LIMITS)
    return a, ctx, a.analyze(ctx, blobs)


def test_contract_edges_point_at_dependencies(case):
    a, ctx, out = run(case, {"a": ["b"], "b": []})
    ext = case[1]
    assert [(e.source, e.target) for e in out.edges] == [(f"src/a{ext}", f"src/b{ext}")]
    assert out.edges[0].line == 1
    assert out.edges[0].resolution == "static"
    assert {m.path for m in out.modules} == {e.path for e in a.select(ctx)}
    assert all(m.components == ("app",) for m in out.modules)


def test_contract_unknowns_are_gaps(case):
    assert run(case, {"a": ["missing_thing"]})[2].gaps


def test_contract_deterministic(case):
    files = {"a": ["b"], "b": ["a"], "c": ["a"]}
    assert run(case, files)[2] == run(case, dict(reversed(files.items())))[2]


def test_contract_end_to_end(case, repo):
    a, ext, fmt = case
    repo.files = {"changesafety.yaml": dump(v2({a.name: {"roots": ["src"]}})),
                  f"src/a{ext}": fmt.format("b"), f"src/b{ext}": fmt.format("c"),
                  f"src/c{ext}": "\n"}  # fmt: skip
    base = repo.commit()
    repo.append(f"src/b{ext}", "\n")
    r = repo.analyze(base, repo.commit(base), registry=AnalyzerRegistry([a]))
    assert modules(r) == {f"src/a{ext}", f"src/b{ext}"}
    assert r["affected_modules"][0]["path"][0]["evidence"][0]["analyzer"] == f"{a.name}@{a.version}"


def test_two_adapters_in_one_repository(repo):
    doc = v2({"python": {"roots": ["py"]}, "toy": {"roots": ["toy"]}},
             artifact_dependencies=[{"dependent": "toy/x.toy", "target": "py/m.py"}])  # fmt: skip
    repo.files = {"changesafety.yaml": dump(doc), "py/m.py": "", "toy/x.toy": "",
                  "toy/y.toy": "needs x\n"}  # fmt: skip
    base = repo.commit()
    repo.append("py/m.py")
    reg = AnalyzerRegistry([PythonAnalyzer(), ToyAnalyzer()])
    r = repo.analyze(base, repo.commit(base), registry=reg)
    assert modules(r) == {"py/m.py", "toy/x.toy", "toy/y.toy"}
    assert gap_kinds(r) == set()
    with pytest.raises(ConfigError, match="no analyzer registered for 'toy'"):
        repo.analyze(base, base)


def test_registry_rejects_conflicts_and_bad_output(repo):
    with pytest.raises(ValueError, match="twice"):
        AnalyzerRegistry([ToyAnalyzer(), ToyAnalyzer()])

    class Broken(ToyAnalyzer):
        def analyze(self, ctx, blobs):
            return Snapshot((), (Edge("x", "y", "k", 1, ""),), (), ())

    repo.files = {"changesafety.yaml": dump(v2({"toy": {"roots": ["."]}}))}
    c = repo.commit()
    with pytest.raises(ToolError, match="unknown node"):
        repo.analyze(c, c, registry=AnalyzerRegistry([Broken()]))


def test_generic_core_does_not_import_python_parsing():
    src = Path(__file__).parents[2] / "src" / "changesafety"
    for folder in ("graph", "planning", "policy", "evidence"):
        for f in (src / folder).glob("*.py"):
            for node in ast.walk(ast.parse(f.read_text())):
                names = []
                if isinstance(node, ast.Import):
                    names = [n.name for n in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                for n in names:
                    assert n not in ("ast", "changesafety.analysis.imports",
                                     "changesafety.analysis.resolve"), f  # fmt: skip

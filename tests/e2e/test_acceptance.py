"""Acceptance tests for impact analysis."""

import json
import subprocess
from dataclasses import replace

import pytest

from changesafety.cli.main import NOTICE, main
from changesafety.errors import ConfigError, InputError
from changesafety.limits import DEFAULT_LIMITS
from tests.helpers import (
    checks,
    components,
    dump,
    edges,
    gap_kinds,
    gh,
    manifest,
    modules,
    snapshot,
)  # fmt: skip


def edit(repo, *names):
    base = repo.commit()
    for n in names:
        repo.append(gh(n))
    return repo.analyze(base, repo.commit(base))


def only(report, *names):
    assert modules(report) == {gh(n) for n in names}
    assert components(report) == set(names)


def test_a1_schedule_change(greenhouse):
    r = edit(greenhouse, "schedule")
    only(r, "schedule", "irrigation")
    assert checks(r) == {"schedule-unit", "irrigation-unit", "irrigation-integration"}
    assert r["coverage"] == {"status": "NO_GAPS_DETECTED", "uncertainty_scope": "repository",
                             "gaps": []}  # fmt: skip
    irr = next(m for m in r["affected_modules"] if m["module"] == gh("irrigation"))
    (step,) = irr["path"]
    assert step["cause"] == f"module:{gh('schedule')}"
    assert step["evidence"][0]["line"] == 1
    assert step["evidence"][0]["statement"] == "from . import schedule"
    assert r["verdict"] == "NO_VERDICT"


def test_a2_diamond(greenhouse):
    r = edit(greenhouse, "units")
    only(r, "units", "soil", "schedule", "irrigation")
    assert len(r["affected_modules"]) == 4
    dist = {m["module"]: m["distance"] for m in r["affected_modules"]}
    assert dist[gh("schedule")] == 1
    assert dist[gh("irrigation")] == 2


def test_a3_cycle(greenhouse):
    only(edit(greenhouse, "alerts"), "alerts", "thresholds")


def test_a4_removed_edge_still_counts(greenhouse):
    base = greenhouse.commit()
    greenhouse.write(gh("irrigation"), "def litres(pct, temp_c):\n    return 0\n")
    greenhouse.append(gh("schedule"))
    r = greenhouse.analyze(base, greenhouse.commit(base))
    only(r, "schedule", "irrigation")
    assert {"source": gh("irrigation"), "target": gh("schedule")} in r["edge_changes"]["removed"]


def test_a4_base_only_edge_propagates(repo):
    # The importer is unchanged, so only the base graph can explain its impact.
    doc = manifest({"a": ["one/**"], "b": ["two/**"]}, python_roots=["one", "two"])
    repo.files = {"changesafety.yaml": dump(doc), "one/a.py": "import b\n", "two/b.py": ""}
    base = repo.commit()
    repo.remove("two/b.py")
    r = repo.analyze(base, repo.commit(base))
    a = next(m for m in r["affected_modules"] if m["module"] == "one/a.py")
    assert a["path"][0]["sides"] == ["base"]


def test_a5_delete(greenhouse):
    base = greenhouse.commit()
    greenhouse.remove(gh("soil"))
    r = greenhouse.analyze(base, greenhouse.commit(base))
    only(r, "soil", "schedule", "irrigation")
    assert gap_kinds(r) == {"unresolved_import"}


def test_a5_rename(greenhouse):
    greenhouse.edit_manifest(lambda d: d["components"]["soil"]["paths"].append(gh("earth")))
    greenhouse.write(gh("lighting"), "from greenhouse import earth\n")
    base = greenhouse.commit()
    greenhouse.write(gh("earth"), greenhouse.files.pop(gh("soil")))
    r = greenhouse.analyze(base, greenhouse.commit(base))
    assert [(f["path"], f["status"]) for f in r["changed_files"]] == [
        (gh("earth"), "added"), (gh("soil"), "deleted")]  # fmt: skip
    assert modules(r) == {gh(n) for n in ("soil", "earth", "schedule", "irrigation", "lighting")}


def test_a6_dynamic_and_conditional(greenhouse):
    greenhouse.write(gh("plugins"), "import importlib\n\n\ndef load(n):\n"
                     "    return importlib.import_module(n)\n")  # fmt: skip
    r = edit(greenhouse, "alerts")
    (gap,) = r["coverage"]["gaps"]
    assert (gap["kind"], gap["path"], gap["line"], gap["status"]) == (
        "dynamic_import", gh("plugins"), 5, "UNKNOWN")  # fmt: skip
    assert r["coverage"]["status"] == "UNKNOWN"
    t = next(m for m in r["affected_modules"] if m["module"] == gh("thresholds"))
    ev = t["path"][0]["evidence"][0]
    assert ev["conditional"] is True
    assert ev["context"] == ["if TYPE_CHECKING"]


def test_a7a_duplicate_across_roots():
    doc = manifest(python_roots=["one", "two"])
    s = snapshot({"one/dup.py": "", "two/dup.py": "", "one/user.py": "import dup\n"}, doc)
    assert {g.kind for g in s.gaps} == {"ambiguous_module", "ambiguous_import"}
    assert all(g.status == "UNKNOWN" for g in s.gaps)
    assert edges(s, "one/user.py") == set()


def test_a7b_parent_initializers():
    files = {"src/a/__init__.py": "", "src/a/b/__init__.py": "", "src/a/b/c.py": "",
             "src/user.py": "import a.b.c\n"}  # fmt: skip
    assert edges(snapshot(files), "src/user.py") == set(files) - {"src/user.py"}


PKG = {"src/pkg/__init__.py": "name = 1\n"}


def test_a7c_from_import_submodule():
    s = snapshot({**PKG, "src/pkg/name.py": "", "src/user.py": "from pkg import name\n"})
    assert edges(s, "src/user.py") == {"src/pkg/__init__.py", "src/pkg/name.py"}


def test_a7d_from_import_attribute():
    s = snapshot({**PKG, "src/user.py": "from pkg import name\n"})
    assert edges(s, "src/user.py") == {"src/pkg/__init__.py"}
    assert s.gaps == ()


def test_a7e_reexport_fan_out(repo):
    repo.files = {
        "changesafety.yaml": dump(manifest()),
        "src/pkg/__init__.py": "from pkg.schedule import run\n",
        "src/pkg/schedule.py": "def run(): ...\n",
        "src/pkg/consumer.py": "import pkg\n",
        "src/pkg/other.py": "X = 1\n",
    }
    base = repo.commit()
    repo.append("src/pkg/schedule.py")
    r = repo.analyze(base, repo.commit(base))
    assert modules(r) == {f"src/pkg/{n}.py" for n in ("schedule", "__init__", "consumer", "other")}


def test_a7f_declared_external():
    s = snapshot({"src/user.py": "import yaml\n"}, manifest(external_imports=["yaml"]))
    assert s.gaps == ()
    assert s.edges == ()
    assert [(e.module, e.origin) for e in s.external] == [("yaml", "declared")]


def test_a7g_declared_dependency(greenhouse):
    greenhouse.edit_manifest(
        lambda d: d["component_dependencies"].append(
            {"dependent": "lighting", "target": "schedule"}
        )
    )
    only(edit(greenhouse, "schedule"), "lighting", "schedule", "irrigation")


def test_a7h_test_only_change(greenhouse):
    base = greenhouse.commit()
    greenhouse.append("tests/test_lighting.py", "from greenhouse import irrigation\n")
    r = greenhouse.analyze(base, greenhouse.commit(base), include_graph=True)
    assert r["changed_files"][0]["check_inputs"] == ["lighting-unit"]
    assert checks(r) == {"lighting-unit"}
    assert modules(r) == set()
    assert not any(e["source"].startswith("tests/") for e in r["graphs"]["head"]["edges"])
    assert any("cross-component imports" in text for text in r["limitations"])


def test_a9_uncommitted_changes_ignored(greenhouse, capsys, monkeypatch):
    base = greenhouse.commit()
    greenhouse.append(gh("schedule"))
    head = greenhouse.commit(base)
    greenhouse.git("checkout", "-q", "--detach", head)
    argv = ["analyze", "--repo", str(greenhouse.path), "--base", base, "--head", head,
            "--format", "json"]  # fmt: skip

    seen = []
    real = subprocess.Popen

    def spy(cmd, *a, **kw):
        seen.append(list(cmd))
        return real(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", spy)
    assert main(argv) == 0
    first = capsys.readouterr()
    (greenhouse.path / gh("units")).write_text("DIRTY = 1\n")
    (greenhouse.path / gh("new")).write_text("")
    (greenhouse.path / "changesafety.yaml").write_text("broken: [")
    assert main(argv) == 0
    second = capsys.readouterr()

    assert first.out == second.out
    assert first.err == second.err == NOTICE + "\n"
    assert "uncommitted" not in first.out
    assert json.loads(first.out)["report_digest"].startswith("sha256:")
    assert seen
    assert not any("status" in cmd for cmd in seen)


@pytest.mark.parametrize("ref", ["does-not-exist", "--output=/tmp/x", "-h", "", "HEAD:README.md"])
def test_a10a_bad_ref(greenhouse, capsys, ref):
    base = greenhouse.commit()
    assert main(["analyze", "--repo", str(greenhouse.path), f"--base={ref}", f"--head={base}"]) == 4
    out = capsys.readouterr()
    assert out.out == ""
    assert "invalid_input" in out.err
    assert "sha256:" not in out.err


def test_a10b_oversized(greenhouse):
    base = greenhouse.commit()
    greenhouse.append(gh("lighting"), "# " + "x" * 2000 + "\n")
    r = greenhouse.analyze(base, greenhouse.commit(base),
                           limits=replace(DEFAULT_LIMITS, max_source_bytes=1000))  # fmt: skip
    (gap,) = r["coverage"]["gaps"]
    assert (gap["kind"], gap["sides"], gap["status"]) == ("oversized_source", ["head"], "UNKNOWN")


@pytest.mark.parametrize("bad", ["../outside/**", "/etc/passwd", "src/../../x"])
def test_a10c_manifest_escape(greenhouse, bad):
    greenhouse.edit_manifest(lambda d: d["components"]["soil"].update(paths=[bad]))
    base = greenhouse.commit()
    with pytest.raises(ConfigError):
        greenhouse.analyze(base, base)


@pytest.mark.parametrize(("mode", "kind"), [("120000", "symlink"), ("160000", "gitlink")])
def test_a10d_irregular_entries(greenhouse, tmp_path, mode, kind):
    outside = tmp_path / "outside.py"
    outside.write_text("import os\n")
    oid = greenhouse.blob(str(outside)) if mode == "120000" else "1" * 40
    c = greenhouse.commit(extra={gh("link"): (mode, oid)})
    r = greenhouse.analyze(c, c, include_graph=True)
    assert gap_kinds(r) == {kind}
    assert gh("link") not in {m["path"] for m in r["graphs"]["head"]["modules"]}


def test_a11_direct_vs_merge_base(greenhouse):
    original = dict(greenhouse.files)
    root = greenhouse.commit()
    greenhouse.append(gh("lighting"))
    base = greenhouse.commit(root)
    greenhouse.files = original
    greenhouse.append(gh("schedule"))
    head = greenhouse.commit(root)

    direct = greenhouse.analyze(base, head)
    assert {f["path"] for f in direct["changed_files"]} == {gh("lighting"), gh("schedule")}
    only(direct, "lighting", "schedule", "irrigation")

    merged = greenhouse.analyze(base, head, compare="merge-base")
    assert {f["path"] for f in merged["changed_files"]} == {gh("schedule")}
    assert merged["comparison"]["base"]["commit"] == root
    assert merged["comparison"]["requested_base"] == base
    only(merged, "schedule", "irrigation")


def test_a12_unrelated_and_crisscross(greenhouse):
    root = greenhouse.commit()
    tree = greenhouse.git("rev-parse", f"{root}^{{tree}}")
    other = greenhouse.commit_tree(tree, msg="unrelated")
    with pytest.raises(InputError, match="no merge base"):
        greenhouse.analyze(root, other, compare="merge-base")
    x = greenhouse.commit_tree(tree, root, msg="x")
    y = greenhouse.commit_tree(tree, root, msg="y")
    left = greenhouse.commit_tree(tree, x, y, msg="left")
    right = greenhouse.commit_tree(tree, y, x, msg="right")
    with pytest.raises(InputError, match="found 2"):
        greenhouse.analyze(left, right, compare="merge-base")


def test_a13_ignore_request(greenhouse):
    base = greenhouse.commit()
    greenhouse.append("README.md", "More text.\n")
    r = greenhouse.analyze(base, greenhouse.commit(base))
    assert r["changed_files"][0]["ignore_request"] == {
        "patterns": ["README.md"], "honored": False, "candidate": True,
        "ineligible_reason": None}  # fmt: skip
    assert gap_kinds(r) == {"unowned_path"}
    assert r["verdict"] == "NO_VERDICT"


def test_a14_unowned_executable(greenhouse):
    base = greenhouse.commit()
    head = greenhouse.commit(base, extra={"run.sh": ("100755", greenhouse.blob("#!/bin/sh\n"))})
    r = greenhouse.analyze(base, head)
    (gap,) = r["coverage"]["gaps"]
    assert (gap["kind"], gap["path"], gap["status"]) == ("unowned_path", "run.sh", "UNKNOWN")

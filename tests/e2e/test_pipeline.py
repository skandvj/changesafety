import json
import os
import subprocess
import sys

import pytest

from changesafety.cli import main as cli
from changesafety.evidence.canonical import digest
from changesafety.evidence.render import render_text
from tests.helpers import Repo, check, checks, components, dump, gap_kinds, gh, manifest, modules


def change(repo, fn, **kw):
    base = repo.commit()
    fn()
    return repo.analyze(base, repo.commit(base), **kw)


def test_no_changes(greenhouse):
    c = greenhouse.commit()
    r = greenhouse.analyze(c, c)
    assert r["changed_files"] == r["proposed_checks"] == r["affected_modules"] == []


def test_shared_input(greenhouse):
    r = change(greenhouse, lambda: greenhouse.append("tests/conftest.py"))
    assert len(checks(r)) == 9
    assert r["proposed_checks"][0]["reasons"][0]["kind"] == "shared_input_changed"


def test_scoped_shared_input_and_prerequisite(greenhouse):
    greenhouse.edit_manifest(lambda d: d["shared_inputs"].append(
        {"paths": ["data/**"], "checks": ["irrigation-integration"]}))  # fmt: skip
    r = change(greenhouse, lambda: greenhouse.write("data/x.json", "{}"))
    assert checks(r) == {"irrigation-integration", "irrigation-unit"}


def test_full_suite_inputs_do_not_confer_ownership(greenhouse):
    r = change(greenhouse, lambda: greenhouse.write("tests/test_new.py", ""))
    assert r["changed_files"][0]["in_full_suite_inputs"] is True
    assert gap_kinds(r) == {"unowned_path"}


def test_ownership_beats_ignore(greenhouse):
    greenhouse.edit_manifest(lambda d: d.update(ignored_paths=["**"]))
    r = change(greenhouse, lambda: greenhouse.append(gh("lighting")))
    ign = r["changed_files"][0]["ignore_request"]
    assert ign["candidate"] is False
    assert components(r) == {"lighting"}


def test_owned_data_file_seeds_whole_component(repo):
    doc = manifest({"c": ["src/c/**", "assets/**"], "d": ["src/d.py"]})
    repo.files = {"changesafety.yaml": dump(doc), "src/c/x.py": "", "src/c/y.py": "",
                  "src/d.py": "import c.x\n"}  # fmt: skip
    r = change(repo, lambda: repo.write("assets/data.json", "{}"))
    assert modules(r) == {"src/c/x.py", "src/c/y.py", "src/d.py"}


def test_removed_check_is_still_reported(greenhouse):
    def drop(d):
        del d["checks"]["irrigation-integration"]
        d["components"]["irrigation"]["checks"].remove("irrigation-integration")
        d["full_suite"]["covers_checks"].remove("irrigation-integration")

    r = change(greenhouse, lambda: greenhouse.edit_manifest(drop))
    gone = next(c for c in r["proposed_checks"] if c["check"] == "irrigation-integration")
    assert gone["present_in"] == ["base"]
    assert components(r) == {"irrigation"}
    assert r["verdict"] == "NO_VERDICT"


def test_removed_declared_dependency(greenhouse):
    dep = {"dependent": "lighting", "target": "schedule"}
    greenhouse.edit_manifest(lambda d: d["component_dependencies"].append(dep))
    r = change(greenhouse, lambda: greenhouse.edit_manifest(
        lambda d: d["component_dependencies"].clear()))  # fmt: skip
    assert components(r) == {"lighting"}


def test_global_manifest_change(greenhouse):
    r = change(
        greenhouse, lambda: greenhouse.edit_manifest(lambda d: d["external_imports"].append("x"))
    )
    assert gap_kinds(r) == {"global_manifest_change"}


def test_component_without_checks(repo):
    doc = manifest()
    doc["components"]["app"]["checks"] = []
    repo.files = {"changesafety.yaml": dump(doc), "src/a.py": ""}
    assert gap_kinds(change(repo, lambda: repo.append("src/a.py"))) == {"component_without_checks"}


def test_cyclic_prerequisites_terminate(repo):
    doc = manifest()
    doc["checks"] = {
        "app-check": check("t", depends_on=["o"]),
        "o": check("u", depends_on=["app-check"]),
    }
    repo.files = {"changesafety.yaml": dump(doc)}
    assert checks(change(repo, lambda: repo.write("t", ""))) == {"app-check", "o"}


def test_digest_covers_body_only(greenhouse):
    r = change(greenhouse, lambda: greenhouse.append(gh("soil")), include_graph=True)
    body = {k: v for k, v in r.items() if k not in ("report_digest", "graphs")}
    assert digest(body) == r["report_digest"]


def test_deterministic_across_clones_and_hash_seeds(greenhouse, tmp_path):
    outs = []
    for i, seed in enumerate(("1", "2")):
        repo = Repo(tmp_path / f"copy{i}")
        repo.files = dict(greenhouse.files)
        base = repo.commit()
        repo.append(gh("units"))
        head = repo.commit(base)
        res = subprocess.run(
            [sys.executable, "-m", "changesafety.cli.main", "analyze", "--repo", str(repo.path),
             "--base", base, "--head", head, "--format", "json"],
            env={**os.environ, "PYTHONHASHSEED": seed}, capture_output=True, text=True, check=True,
        )  # fmt: skip
        outs.append(res.stdout)
    assert outs[0] == outs[1]
    assert json.loads(outs[0])["kind"] == "analysis"


def test_text_output_escapes_controls(repo):
    repo.files = {"changesafety.yaml": dump(manifest()), "src/a.py": "",
                  "src/b.py": "if x == '\u202e':\n    import a\n"}  # fmt: skip
    text = render_text(change(repo, lambda: repo.append("src/a.py")))
    assert "src/b.py imports src/a.py" in text
    assert "no verdict" in text
    assert "\u202e" not in text


def test_cli_exit_codes(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["check", "--format", "xml"])
    assert e.value.code == 4

    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(cli, "analyze", boom)
    assert cli.main(["analyze", "--base", "a", "--head", "b"]) == 3
    assert "tool_error" in capsys.readouterr().err


def test_shared_input_without_checks(repo):
    doc = manifest({}, shared_inputs=[{"paths": ["cfg"]}])
    repo.files = {"changesafety.yaml": dump(doc), "src/a.py": ""}
    assert gap_kinds(change(repo, lambda: repo.write("cfg", "x"))) == {"unowned_path"}

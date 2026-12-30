from pathlib import Path

import pytest
import yaml

from changesafety.evidence.render import render_text
from tests.helpers import checks, components, gap_kinds, modules

EXPECTED = yaml.safe_load(
    (Path(__file__).parent.parent / "fixtures" / "polyglot_expected.yaml").read_text()
)["scenarios"]


def _dep(pair):
    return {"dependent": pair[0], "target": pair[1], "relation": "DEPENDS_ON"}


def apply(repo, sc):
    repo.files.update(sc.get("base_write", {}))
    for comp, extra in sc.get("base_manifest", {}).get("own", {}).items():
        repo.edit_manifest(lambda d, c=comp, x=extra: d["components"][c]["paths"].extend(x))
    if "base_dependency" in sc:
        repo.edit_manifest(lambda d: d["artifact_dependencies"].append(_dep(sc["base_dependency"])))
    base = repo.commit()
    repo.files.update(sc.get("write", {}))
    for p in sc.get("edit", []):
        repo.append(p, "\n")
    for p in sc.get("delete", []):
        repo.remove(p)
    if "add_dependency" in sc:
        repo.edit_manifest(lambda d: d["artifact_dependencies"].append(_dep(sc["add_dependency"])))
    if "remove_dependency" in sc:
        pair = sc["remove_dependency"]
        repo.edit_manifest(
            lambda d: d.update(
                artifact_dependencies=[
                    x for x in d["artifact_dependencies"] if [x["dependent"], x["target"]] != pair
                ]
            )
        )
    if comp := sc.get("delete_component"):

        def drop(d):
            for c in d["components"].pop(comp)["checks"]:
                del d["checks"][c]
                d["full_suite"]["covers_checks"].remove(c)

        repo.edit_manifest(drop)
    return base, repo.commit(base)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_scenario(polyglot, name):
    sc = EXPECTED[name]
    r = polyglot.analyze(*apply(polyglot, sc))
    assert modules(r) == set(sc["artifacts"])
    assert components(r) == set(sc["components"])
    assert checks(r) == set(sc["checks"])
    assert gap_kinds(r) == set(sc["gaps"])


def test_provenance_distinguishes_static_and_declared(polyglot):
    r = polyglot.analyze(*apply(polyglot, EXPECTED["python_module_changes"]))
    s = next(m for m in r["affected_modules"] if m["module"] == "scripts/deploy.sh")
    ev = [step["evidence"][0] for step in s["path"]]
    assert [(e["relation"], e["resolution"]) for e in ev] == [
        ("IMPORTS", "static"), ("DEPENDS_ON", "declared"), ("INVOKES", "declared")]  # fmt: skip
    assert ev[0]["analyzer"].startswith("python@")
    assert ev[0]["line"] == 1
    assert ev[2]["analyzer"] == "manifest@1"
    text = render_text(r)
    assert "scripts/deploy.sh invokes Dockerfile  (declared in manifest)" in text
    assert "Affected artifacts" in text


def test_removed_declaration_keeps_base_provenance(polyglot):
    r = polyglot.analyze(*apply(polyglot, EXPECTED["declared_dependency_changes"]))
    assert {"source": "scripts/deploy.sh", "target": "deploy/service.yaml"} in r["edge_changes"][
        "removed"
    ]
    s = next(m for m in r["affected_modules"] if m["module"] == "scripts/deploy.sh")
    assert "artifact_dependencies removed" in s["seed_reason"]


def test_repeatable(polyglot):
    pair = apply(polyglot, EXPECTED["shared_schema_changes"])
    assert polyglot.analyze(*pair, include_graph=True) == polyglot.analyze(
        *pair, include_graph=True
    )


def test_inventory(polyglot):
    polyglot.write("bin/tool", "#!/usr/bin/env -S bash -e\necho hi\n")
    c = polyglot.commit()
    inv = {
        a["path"]: a
        for a in polyglot.analyze(c, c, include_graph=True)["graphs"]["head"]["artifacts"]
    }
    got = {p: (a["type"], a["language"], a["support"]) for p, a in inv.items()}
    assert got["Dockerfile"] == ("build", "dockerfile", "declared")
    assert got["api/booking.proto"] == ("schema", "protobuf", "declared")
    assert got["scripts/deploy.sh"] == ("script", "shell", "declared")
    assert got["deploy/service.yaml"] == ("config", "yaml", "declared")
    assert got["src/ferry/fares.py"] == ("source", "python", "analyzed")
    assert got["tests/test_fares.py"] == ("test", "python", "input")
    assert got["README.md"] == ("documentation", None, "documentation")
    assert got["bin/tool"] == ("script", "shell", "unsupported")
    assert inv["bin/tool"]["classified_by"] == "shebang"
    assert inv["Dockerfile"]["components"] == ["release"]


def test_relabeling_code_as_docs_does_not_hide_it(polyglot):
    polyglot.write("tool.go", "package main\n")
    polyglot.edit_manifest(
        lambda d: d["artifacts"].append({"paths": ["tool.go"], "type": "documentation"})
    )
    c = polyglot.commit()
    assert gap_kinds(polyglot.analyze(c, c)) == {"unsupported_artifact"}


def test_scripts_are_not_executed(polyglot, tmp_path):
    marker = tmp_path / "ran"
    polyglot.write("scripts/deploy.sh", f"#!/bin/sh\ntouch {marker}\n")
    polyglot.write("Makefile", f"all:\n\ttouch {marker}\n")
    c = polyglot.commit(extra={"run": ("100755", polyglot.blob(f"#!/bin/sh\ntouch {marker}\n"))})
    polyglot.analyze(c, c)
    assert not marker.exists()

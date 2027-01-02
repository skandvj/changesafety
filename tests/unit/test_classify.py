import pytest

from changesafety.analysis.classify import classify
from changesafety.analysis.manifest import parse_manifest
from changesafety.errors import ConfigError
from changesafety.git.adapter import TreeEntry
from tests.helpers import dump, edges, manifest, snapshot

M = parse_manifest(dump(manifest()).encode())


@pytest.mark.parametrize(
    ("path", "kind", "lang"),
    [
        ("main.go", "source", "go"),
        ("A.java", "source", "java"),
        ("a.tsx", "source", "typescript"),
        ("a.swift", "source", "swift"),
        ("a.rs", "source", "rust"),
        ("a.cpp", "source", "cpp"),
        ("q.sql", "source", "sql"),
        ("db/migrations/1.sql", "migration", "sql"),
        ("Makefile", "build", "make"),
        (".github/workflows/ci.yml", "build", "yaml"),
        ("main.tf", "infra", "terraform"),
        ("chart/Chart.yaml", "infra", "yaml"),
        ("x_test.go", "test", "go"),
        ("LICENSE", "documentation", None),
        ("site/docs/index.html", "documentation", None),
        ("blob", "unknown", None),
    ],
)
def test_by_name(path, kind, lang):
    c = classify(TreeEntry(path, "100644", "0", 1), M)
    assert (c.type, c.language) == (kind, lang)


@pytest.mark.parametrize(
    ("prefix", "kind", "lang"),
    [(b"#!/usr/bin/python3.12\n", "script", "python"), (b"#!/opt/weird\n", "script", "unknown"),
     (b"#!", "script", "unknown"), (b"\0\1", "binary", None)],
)  # fmt: skip
def test_by_content(prefix, kind, lang):
    c = classify(TreeEntry("thing", "100644", "0", 9), M, prefix)
    assert (c.type, c.language) == (kind, lang)


def v2(**kw):
    return dump({"version": 2, "components": {}, "checks": {}, **kw}).encode()


@pytest.mark.parametrize(
    "kw",
    [
        {"python_roots": ["src"]},
        {"artifact_dependencies": [{"dependent": "a/*", "target": "b"}]},
        {"artifact_dependencies": [{"dependent": "a", "target": "a"}]},
        {"artifact_dependencies": [{"dependent": "a", "target": "b", "relation": "GENERATES"}]},
        {"artifact_dependencies": [{"dependent": "../a", "target": "b"}]},
        {"artifacts": [{"paths": ["a"], "type": "nope"}]},
        {"artifacts": [{"paths": ["a"], "coverage": "full"}]},
        {"analyzers": {"python": {"roots": ["src"], "external_imports": ["a-b"]}}},
    ],
)
def test_invalid_v2(kw):
    with pytest.raises(ConfigError):
        parse_manifest(v2(**kw))


def test_unsupported_version_message():
    with pytest.raises(ConfigError, match="unsupported manifest version '3'"):
        parse_manifest(b"version: 3\n")


def test_import_namespace_subpackage():
    s = snapshot({"src/ns/a.py": "", "src/u.py": "import ns\n"})
    assert edges(s, "src/u.py") == {"src/ns/a.py"}


def test_empty_root_is_gap():
    assert [g.kind for g in snapshot({"lib/a.py": ""}).gaps] == ["empty_source_root"]

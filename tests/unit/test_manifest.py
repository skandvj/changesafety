import pytest

from changesafety.analysis.manifest import parse_manifest
from changesafety.analysis.manifest_diff import diff_manifests
from changesafety.analysis.paths import matches
from changesafety.errors import ConfigError
from tests.helpers import check, dump, greenhouse_files, manifest


def parse(doc):
    return parse_manifest(dump(doc).encode())


def test_greenhouse_manifest_is_valid():
    m = parse_manifest(greenhouse_files()["changesafety.yaml"].encode())
    assert m.checks["irrigation-integration"].depends_on == ("irrigation-unit",)


def test_digest_ignores_formatting_and_set_order():
    a = parse(manifest({"app": ["src/a/**", "src/b/**"]}))
    text = "# comment\n" + dump(manifest({"app": ["src/b/**", "src/a/**"]}))
    assert parse_manifest(text.encode()).digest == a.digest


def test_arg_order_is_significant():
    a, b = manifest(), manifest()
    a["checks"]["app-check"]["args"] = ["x", "y"]
    b["checks"]["app-check"]["args"] = ["y", "x"]
    assert parse(a).digest != parse(b).digest


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"- a list",
        b"version: [",
        b"\xff\xfe",
        b"version: 1\nversion: 1\n",
        b"a: &x [1]\nb: *x\n",
        b"a: !!python/object/apply:os.system ['true']\n",
        b"a: " + b"[" * 100 + b"]" * 100,
        b"a: 1\n---\nb: 2\n",
        b"1: 2\n",
        b"? [a]\n: b\n",
        b"a: 2026-99-99\n",
        b"#" * 300_000,
    ],
)
def test_rejects_bad_yaml(raw):
    with pytest.raises(ConfigError):
        parse_manifest(raw)


@pytest.mark.parametrize(
    "override",
    [
        {"version": 2},
        {"version": True},
        {"surprise": 1},
        {"python_roots": []},
        {"python_roots": ["src", "src/inner"]},
        {"python_roots": [".", "src"]},
        {"python_roots": ["src/*"]},
        {"python_roots": ["../src"]},
        {"external_imports": ["my-package"]},
        {"ignored_paths": ["docs/[ab].md"]},
        {"ignored_paths": ["docs/a**"]},
        {"ignored_paths": ["C:/x"]},
        {"ignored_paths": ["a\\b"]},
        {"ignored_paths": ["a.md", "a.md"]},
        {"components": {"app": {"paths": [], "checks": ["missing"]}}},
        {"components": {"bad id": {"paths": [], "checks": []}}},
        {"checks": {"app-check": check(timeout_seconds=0)}},
        {"checks": {"app-check": check(required="yes")}},
        {"checks": {"app-check": check(depends_on=["app-check"])}},
        {"component_dependencies": [{"dependent": "app", "target": "app"}]},
        {"component_dependencies": [{"dependent": "app", "target": "nope"}]},
        {"shared_inputs": [{"paths": []}]},
        {"full_suite": {"executor": "pytest", "args": [], "inputs": []}},
        {"policy": {"mode": 3}},
    ],
)
def test_rejects_invalid_schema(override):
    with pytest.raises(ConfigError):
        parse(manifest(**override))


@pytest.mark.parametrize(
    ("pattern", "path", "expected"),
    [
        ("README.md", "README.md", True),
        ("README.md", "readme.md", False),
        ("src/**", "src/a/b.py", True),
        ("src/**", "src", False),
        ("src/**", "srcx/a.py", False),
        ("docs/**/*.md", "docs/a.md", True),
        ("docs/**/*.md", "docs/x/y/a.md", True),
        ("docs/*.md", "docs/x/a.md", False),
        ("**/conftest.py", "conftest.py", True),
        ("**", "a/b", True),
        ("t?st_*.py", "test_a.py", True),
        ("*a*a*b", "aaaa", False),
    ],
)
def test_globs(pattern, path, expected):
    assert matches(pattern, path) is expected


def test_manifest_diff():
    a = manifest({"x": ["src/x/**"], "y": ["src/y/**"]})
    b = manifest({"x": ["src/x/**"], "z": ["src/z/**"]}, policy={"mode": "shadow"})
    b["checks"]["x-check"]["required"] = False
    got = {(c.section, c.id): c for c in diff_manifests(parse(a), parse(b))}
    assert got[("components", "y")].change == "removed"
    assert got[("checks", "z-check")].change == "added"
    assert got[("policy", "mode")].change == "added"
    (f,) = got[("checks", "x-check")].fields
    assert (f.field, f.base, f.head) == ("required", True, False)


def test_handbook_example_manifest():
    text = """
version: 1
python_roots: [src]
external_imports: [yaml]  # import names, not distribution names
ignored_paths: [README.md, docs/**/*.md]
component_dependencies: []
components:
  auth:
    paths: [src/auth/**]
    checks: [auth-unit]
checks:
  auth-unit:
    executor: pytest
    args: [tests/unit/test_auth.py]
    inputs: [tests/unit/test_auth.py, tests/conftest.py, conftest.py, pyproject.toml]
    timeout_seconds: 60
    required: true
full_suite:
  executor: pytest
  args: [tests]
  inputs: [tests/**, src/**, conftest.py, pyproject.toml]
  timeout_seconds: 300
  covers_checks: [auth-unit]
policy:
  unknown_dependency: full_suite_or_inconclusive
  execution_mode: shadow
"""
    assert parse_manifest(text.encode()).policy["execution_mode"] == "shadow"

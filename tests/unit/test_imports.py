import contextlib

import pytest

from changesafety.analysis.imports import ParseFailure, parse_source
from tests.helpers import edges, manifest, snapshot


def one(src: str):
    (imp,) = parse_source(src.encode()).imports
    return imp


@pytest.mark.parametrize(
    ("src", "context", "conditional"),
    [
        ("import a", (), False),
        ("if X:\n import a", ("if X",), True),
        ("if X:\n pass\nelse:\n import a", ("else of if X",), True),
        ("try:\n import a\nexcept E:\n pass", ("try",), True),
        ("try:\n pass\nexcept E:\n import a", ("except E",), True),
        ("try:\n pass\nexcept* E:\n import a", ("except E",), True),
        ("try:\n pass\nfinally:\n import a", ("finally",), True),
        ("for i in y:\n import a", ("for",), True),
        ("while y:\n import a", ("while y",), True),
        ("match y:\n case 1:\n  import a", ("case 1",), True),
        ("def f():\n import a", ("def f",), False),
        ("async def f():\n import a", ("def f",), False),
        ("class C:\n if X:\n  import a", ("class C", "if X"), True),
        ("with y:\n import a", (), False),
    ],
)
def test_context(src, context, conditional):
    imp = one(src)
    assert (imp.context, imp.conditional) == (context, conditional)


@pytest.mark.parametrize(
    "src",
    [
        "__import__('a')",
        "exec('import a')",
        "f = eval",
        "import importlib\nimportlib.import_module('a')",
        "import importlib as il\nil.import_module('a')",
        "from importlib import import_module as load",
        "from importlib import *",
        "def f():\n il.import_module('a')\nimport importlib as il",
        "import importlib.util\nimportlib.util.spec_from_file_location('a', 'b')",
        "from importlib import metadata\nmetadata.entry_points()",
        "import runpy\nrunpy.run_path('x')",
        "import pkgutil\npkgutil.iter_modules()",
        "def __getattr__(name): ...",
        "import os\ngetattr(os, name)",
        "import importlib\ngetattr(importlib, 'import_module')",
        "import os\nvars(os)",
    ],
)
def test_dynamic_detected(src):
    assert parse_source(src.encode()).dynamic


@pytest.mark.parametrize(
    "src",
    [
        "model.eval()",
        "importlib = object()\nimportlib.import_module",
        "class C:\n def __getattr__(self, n): ...",
        "import os\ngetattr(os, 'sep')",
        "getattr(obj, name)",
        "from importlib import resources",
    ],
)
def test_dynamic_not_flagged(src):
    assert parse_source(src.encode()).dynamic == ()


@pytest.mark.parametrize("raw", [b"def (", b"\x00", b"\xff\xfe\xfa", b"x = " + b"(" * 500])
def test_parse_failures(raw):
    with pytest.raises(ParseFailure):
        parse_source(raw)


def test_deep_expression_does_not_crash():
    src = b"if " + b"a+" * 5000 + b"a:\n import x\n"
    with contextlib.suppress(ParseFailure):
        assert len(parse_source(src).imports) == 1


def test_encoding_cookie():
    assert parse_source(b"# coding: latin-1\n# \xe9\nimport a\n").imports[0].module == "a"


TREE = {"src/p/__init__.py": "", "src/p/q/__init__.py": "", "src/p/q/r.py": "", "src/p/s.py": ""}


@pytest.mark.parametrize(
    ("where", "src", "expected"),
    [
        ("src/p/q/m.py", "from . import r", {"src/p/q/r.py"}),
        ("src/p/q/m.py", "from ..s import thing", {"src/p/s.py"}),
        ("src/p/q/m.py", "from .. import s", {"src/p/s.py"}),
        ("src/p/q/__init__.py", "from .r import x", {"src/p/q/r.py"}),
        ("src/p/q/__init__.py", "from .. import s", {"src/p/s.py"}),
    ],
)
def test_relative_imports(where, src, expected):
    s = snapshot({**TREE, where: src})
    assert {e.target for e in s.edges if e.source == where and e.line} >= expected
    assert s.gaps == ()


@pytest.mark.parametrize(
    ("where", "src", "kind"),
    [
        ("src/top.py", "from . import p", "invalid_relative_import"),
        ("src/p/m.py", "from .. import p", "invalid_relative_import"),
        ("src/top.py", "import p.missing", "unresolved_import"),
        ("src/top.py", "import requests", "unresolved_import"),
        ("src/top.py", "import p.s.deeper", "unresolved_import"),
        ("src/top.py", "def (", "parse_error"),
        ("src/my-script.py", "", "unimportable_path"),
    ],
)
def test_resolution_gaps(where, src, kind):
    assert [g.kind for g in snapshot({**TREE, where: src}).gaps] == [kind]


def test_local_wins_over_stdlib_and_external():
    s = snapshot({"src/yaml.py": "", "src/json.py": "", "src/u.py": "import yaml, json"},
                 manifest(external_imports=["yaml"]))  # fmt: skip
    assert edges(s, "src/u.py") == {"src/yaml.py", "src/json.py"}
    assert s.external == ()


def test_external_prefix():
    doc = manifest(external_imports=["google.cloud"])
    src = "import google.cloud.storage\nfrom google import cloud\nimport os.path\n"
    s = snapshot({"src/u.py": src}, doc)
    assert s.gaps == ()
    assert {e.origin for e in s.external} == {"declared", "stdlib"}
    assert snapshot({"src/u.py": "import google.cloudy"}, doc).gaps


def test_namespace_package():
    files = {"src/ns/a.py": "", "src/u.py": "from ns import a\n"}
    s = snapshot(files)
    assert edges(s, "src/u.py") == {"src/ns/a.py"}
    assert s.gaps == ()
    s = snapshot({**files, "src/u.py": "from ns import b\n"})
    assert [g.kind for g in s.gaps] == ["unresolved_import"]


def test_star_import_includes_submodules():
    s = snapshot({**TREE, "src/u.py": "from p import *\n"})
    assert edges(s, "src/u.py") == {"src/p/__init__.py", "src/p/s.py", "src/p/q/__init__.py"}


@pytest.mark.parametrize("clash", ["src/p.py", "src/p/s/t.py"])
def test_module_directory_clash(clash):
    s = snapshot({**TREE, clash: "", "src/u.py": "import p.s"})
    assert {g.kind for g in s.gaps} == {"ambiguous_module", "ambiguous_import"}


def test_repo_root_as_source_root():
    s = snapshot({"a.py": "import b", "b.py": ""}, manifest({"app": ["**"]}, python_roots=["."]))
    assert edges(s, "a.py") == {"b.py"}


def test_sibling_import_in_the_same_directory():
    files = {
        "src/pkg/boot/sel_core.py": "",
        "src/pkg/boot/sel_plugin.py": "import sel_core\nfrom sel_core import boot\n",
        "src/pkg/other.py": "import sel_core\n",
    }
    s = snapshot(files)
    assert edges(s, "src/pkg/boot/sel_plugin.py") == {"src/pkg/boot/sel_core.py"}
    assert [g.kind for g in s.gaps] == ["unresolved_import"]
    assert s.gaps[0].path == "src/pkg/other.py"

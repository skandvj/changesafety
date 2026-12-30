"""Classify tracked files from names, manifest rules, and a bounded prefix of content."""

from dataclasses import dataclass
from pathlib import PurePosixPath

from changesafety.analysis.ignore import ineligibility
from changesafety.analysis.manifest import Manifest
from changesafety.analysis.ownership import irregular_kind
from changesafety.analysis.paths import matches
from changesafety.git.adapter import TreeEntry

CLASSIFIER_VERSION = "1"
SNIFF_BYTES = 256


@dataclass(frozen=True)
class Classification:
    type: str
    language: str | None
    method: str  # manifest | filename | path | extension | shebang | content | mode | none


_NAMES: dict[str, tuple[str, str | None]] = {
    "Dockerfile": ("build", "dockerfile"),
    "Containerfile": ("build", "dockerfile"),
    "Makefile": ("build", "make"),
    "GNUmakefile": ("build", "make"),
    "CMakeLists.txt": ("build", "cmake"),
    "BUILD": ("build", "starlark"),
    "BUILD.bazel": ("build", "starlark"),
    "Jenkinsfile": ("build", "groovy"),
    "pom.xml": ("build", "xml"),
    "build.gradle": ("build", "groovy"),
    "build.gradle.kts": ("build", "kotlin"),
    "go.mod": ("build", "go"),
    "go.sum": ("build", None),
    "Cargo.toml": ("build", "toml"),
    "Cargo.lock": ("build", None),
    "package.json": ("build", "json"),
    "package-lock.json": ("build", "json"),
    "pyproject.toml": ("build", "toml"),
    "setup.cfg": ("build", "ini"),
    "requirements.txt": ("build", None),
    "Package.swift": ("build", "swift"),
    "Chart.yaml": ("infra", "yaml"),
    ".gitignore": ("data", None),
    ".gitattributes": ("config", None),
    ".dockerignore": ("config", None),
    ".editorconfig": ("config", "ini"),
}

_EXT: dict[str, tuple[str, str | None]] = {}


def _reg(kind: str, table: dict[str, str]) -> None:
    for lang, exts in table.items():
        for ext in exts.split():
            _EXT["." + ext] = (kind, lang or None)


_reg("source", {
    "python": "py pyi pyw", "go": "go", "java": "java", "kotlin": "kt kts",
    "javascript": "js mjs cjs jsx", "typescript": "ts tsx mts cts", "swift": "swift",
    "rust": "rs", "c": "c h", "cpp": "cc cpp cxx hpp hh", "ruby": "rb", "csharp": "cs",
    "php": "php", "scala": "scala",
})  # fmt: skip
_reg("script", {"shell": "sh bash zsh ksh", "powershell": "ps1", "perl": "pl", "batch": "bat"})
_reg("source", {"sql": "sql"})
_reg("schema", {"protobuf": "proto", "graphql": "graphql gql", "thrift": "thrift",
                "avro": "avsc", "xml": "xsd"})  # fmt: skip
_reg("build", {"make": "mk", "cmake": "cmake", "starlark": "bzl", "dockerfile": "dockerfile"})
_reg("infra", {"terraform": "tf tfvars", "hcl": "hcl"})
_reg("config", {"yaml": "yaml yml", "toml": "toml", "json": "json", "ini": "ini cfg conf",
                "xml": "xml", "properties": "properties"})  # fmt: skip
_reg("data", {"": "png jpg jpeg gif ico csv tsv"})

_SHEBANG = {"sh": "shell", "bash": "shell", "zsh": "shell", "dash": "shell", "ksh": "shell",
            "python": "python", "node": "javascript", "ruby": "ruby", "perl": "perl"}  # fmt: skip


def _by_name(path: str) -> Classification | None:
    p = PurePosixPath(path)
    name, dirs = p.name, [d.lower() for d in p.parts[:-1]]
    ext = p.suffix.lower()
    if name in _NAMES:
        return Classification(*_NAMES[name], "filename")
    if name.startswith("Dockerfile."):
        return Classification("build", "dockerfile", "filename")
    if path.startswith(".github/workflows/") and ext in (".yml", ".yaml"):
        return Classification("build", "yaml", "path")
    if ext == ".sql" and {"migrations", "migration", "migrate"} & set(dirs):
        return Classification("migration", "sql", "path")
    if name.endswith((".schema.json", ".schema.yaml")) or name in ("openapi.yaml", "openapi.json"):
        return Classification("schema", _EXT[ext][1], "filename")
    if ext in _EXT:
        kind, lang = _EXT[ext]
        if kind == "source" and (name.startswith("test_") or "_test." in name or ".test." in name):
            kind = "test"
        return Classification(kind, lang, "extension")
    return None


def needs_sniff(entry: TreeEntry) -> bool:
    return entry.is_regular and entry.size > 0 and _by_name(entry.path) is None


def _shebang(prefix: bytes) -> str | None:
    if not prefix.startswith(b"#!"):
        return None
    words = prefix[2:].split(b"\n", 1)[0].decode("ascii", "replace").split()
    if not words:
        return "unknown"
    prog = words[0].rsplit("/", 1)[-1]
    if prog == "env":
        rest = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
        prog = rest[0] if rest else "unknown"
    return _SHEBANG.get(prog.rstrip("0123456789."), "unknown")


def classify(entry: TreeEntry, manifest: Manifest, prefix: bytes = b"") -> Classification:
    if not entry.is_regular:
        return Classification("irregular", None, f"mode:{irregular_kind(entry)}")
    prefix = prefix[:SNIFF_BYTES]
    found = _by_name(entry.path)
    if found is None:
        if lang := _shebang(prefix):
            found = Classification("script", lang, "shebang")
        elif ineligibility(entry.path, [entry], False) is None:
            found = Classification("documentation", None, "filename")
        elif entry.mode == "100755":
            found = Classification("script", None, "mode")
        elif b"\0" in prefix:
            found = Classification("binary", None, "content")
        else:
            found = Classification("unknown", None, "none")
    for rule in manifest.artifacts:
        if any(matches(p, entry.path) for p in rule.paths):
            if rule.type or rule.language:
                return Classification(rule.type or found.type, rule.language or found.language,
                                      "manifest")  # fmt: skip
            break
    return found


def is_declared(entry: TreeEntry, manifest: Manifest) -> bool:
    for rule in manifest.artifacts:
        if any(matches(p, entry.path) for p in rule.paths):
            return rule.declared
    return False

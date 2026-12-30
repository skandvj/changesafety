"""Builders for synthetic repositories. Nothing here touches a real project."""

import hashlib
import os
import subprocess
from pathlib import Path

import yaml

from changesafety.analysis.manifest import parse_manifest
from changesafety.analysis.pipeline import analyze
from changesafety.analysis.resolve import build_snapshot
from changesafety.git.adapter import TreeEntry
from changesafety.limits import DEFAULT_LIMITS

GREENHOUSE = Path(__file__).resolve().parent.parent / "examples" / "synthetic_python_repo"

GIT_ENV = {
    "PATH": os.environ["PATH"],
    "HOME": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_AUTHOR_NAME": "Fixture",
    "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
    "GIT_COMMITTER_NAME": "Fixture",
    "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
    "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
}


def greenhouse_files() -> dict[str, str]:
    return {
        p.relative_to(GREENHOUSE).as_posix(): p.read_text()
        for p in sorted(GREENHOUSE.rglob("*"))
        if p.is_file() and p.name != ".DS_Store"
    }


def check(*inputs: str, **extra) -> dict:
    return {"executor": "pytest", "args": list(inputs), "inputs": list(inputs),
            "timeout_seconds": 30, "required": True, **extra}  # fmt: skip


def manifest(components: dict[str, list[str]] | None = None, **extra) -> dict:
    components = {"app": ["src/**"]} if components is None else components
    doc = {
        "version": 1,
        "python_roots": ["src"],
        "components": {c: {"paths": p, "checks": [f"{c}-check"]} for c, p in components.items()},
        "checks": {f"{c}-check": check(f"tests/test_{c}.py") for c in components},
    }
    doc.update(extra)
    return doc


def dump(doc: dict) -> str:
    return yaml.safe_dump(doc, sort_keys=False)


class Repo:
    """A throwaway Git repository built with plumbing, so commits are reproducible."""

    def __init__(self, path: Path, object_format: str = "sha1"):
        self.path = path
        path.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main", f"--object-format={object_format}")
        self.files: dict[str, str] = {}

    def git(self, *args: str, stdin: bytes | str = b"") -> str:
        data = stdin.encode() if isinstance(stdin, str) else stdin
        res = subprocess.run(
            ["git", *args], cwd=self.path, env=GIT_ENV, input=data, capture_output=True, check=True
        )
        return res.stdout.decode().strip()

    def write(self, path: str, content: str) -> None:
        self.files[path] = content

    def append(self, path: str, content: str = "\nEDITED = True\n") -> None:
        self.files[path] += content

    def remove(self, path: str) -> None:
        del self.files[path]

    def edit_manifest(self, fn) -> None:
        doc = yaml.safe_load(self.files["changesafety.yaml"])
        fn(doc)
        self.write("changesafety.yaml", dump(doc))

    def commit(self, *parents: str, extra: dict[str, tuple[str, str]] | None = None) -> str:
        """Commit current files. `extra` maps path -> (mode, oid) for special entries."""
        stream = b"commit refs/fixture/tmp\ncommitter Fixture <f@example.invalid> 0 +0000\n"
        stream += b"data 1\nx\ndeleteall\n"
        for p, c in self.files.items():
            data = c.encode()
            stream += f"M 100644 inline {p}\ndata {len(data)}\n".encode() + data + b"\n"
        for p, (mode, oid) in (extra or {}).items():
            stream += f"M {mode} {oid} {p}\n".encode()
        self.git("fast-import", "--quiet", "--force", stdin=stream + b"\n")
        tree = self.git("rev-parse", "refs/fixture/tmp^{tree}")
        return self.commit_tree(tree, *parents)

    def commit_tree(self, tree: str, *parents: str, msg: str = "fixture") -> str:
        args = [a for p in parents for a in ("-p", p)]
        return self.git("commit-tree", tree, *args, "-m", msg)

    def blob(self, content: str) -> str:
        return self.git("hash-object", "-w", "--stdin", stdin=content)

    def analyze(self, base: str, head: str, **kw) -> dict:
        return analyze(self.path, base, head, **kw)


def snapshot(files: dict[str, str], doc: dict | None = None, limits=DEFAULT_LIMITS):
    """Build a graph in memory without Git."""
    m = parse_manifest(dump(doc or manifest()).encode())
    tree, blobs = {}, {}
    for path, text in files.items():
        oid = hashlib.sha1(text.encode()).hexdigest()
        blobs[oid] = text.encode()
        tree[path] = TreeEntry(path, "100644", oid, len(blobs[oid]))
    return build_snapshot(m, tree, blobs, limits)


def edges(snap, source: str) -> set[str]:
    return {e.target for e in snap.edges if e.source == source}


def modules(report: dict) -> set[str]:
    return {m["module"] for m in report["affected_modules"]}


def components(report: dict) -> set[str]:
    return {c["component"] for c in report["affected_components"]}


def checks(report: dict) -> set[str]:
    return {c["check"] for c in report["proposed_checks"]}


def gap_kinds(report: dict) -> set[str]:
    return {g["kind"] for g in report["coverage"]["gaps"]}


def gh(name: str) -> str:
    return f"src/greenhouse/{name}.py"


POLYGLOT = GREENHOUSE.parent / "polyglot_repo"


def polyglot_files() -> dict[str, str]:
    return {
        p.relative_to(POLYGLOT).as_posix(): p.read_text()
        for p in sorted(POLYGLOT.rglob("*"))
        if p.is_file() and p.name != ".DS_Store"
    }

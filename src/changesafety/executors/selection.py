"""Per-test selection from a recording of an earlier full-suite run.

Shadow mode reports the selection and still runs every test. Selected mode
runs only the chosen tests. A missing recording or a selector error runs
everything. Analysis still reads committed Git objects only.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Mapping
from typing import Any, cast

from changesafety.analysis.pipeline import Analysis
from changesafety.errors import ChangeSafetyError
from changesafety.evidence.canonical import digest
from changesafety.executors.contract import ExecutionResult, Outcome
from changesafety.git.adapter import GitRepo, TreeEntry
from changesafety.limits import DEFAULT_LIMITS
from changesafety.selector.index import Index, Recording
from changesafety.selector.select import select
from changesafety.storage.local import LocalStore

SCHEMA = "changesafety.selection/v1"
MAX_CANDIDATES = 20
MAX_RECORDING_BYTES = 50_000_000
BOOT_FILES = ("sel_plugin.py", "sel_core.py", "sel_child.py", "sitecustomize.py")


def key(analysis: Analysis, task: Mapping[str, Any]) -> str:
    roots = analysis.report["repository"]["root_commits"]
    parts = [SCHEMA, roots, task["definition"], task["executor_version"]]
    return digest(parts).removeprefix("sha256:")


def complete(res: ExecutionResult) -> bool:
    """Whether the suite finished and left a recording."""
    if "sel.json.gz" not in res.files or not res.cases or res.collected < 1:
        return False
    if res.outcome in (Outcome.SUCCESS, Outcome.TEST_FAILED):
        return res.exit_code in (0, 1)
    return (
        res.outcome == Outcome.UNSUPPORTED
        and res.exit_code == 0
        and ("not run to a pass" in res.reason or res.reason == "no test passed")
    )


def load_recording(path_bytes: bytes) -> dict[str, Any]:
    if len(path_bytes) > MAX_RECORDING_BYTES:
        raise ValueError("recording exceeds the size limit")
    doc = json.loads(gzip.decompress(path_bytes))
    if not isinstance(doc, dict) or "tests" not in doc or "table" not in doc:
        raise ValueError("recording is not usable")
    return doc


def _python(tree: Mapping[str, TreeEntry]) -> list[TreeEntry]:
    return [e for p, e in sorted(tree.items()) if p.endswith(".py") and e.is_regular]


def sources(repo: GitRepo, tree: Mapping[str, TreeEntry]) -> dict[str, bytes]:
    entries = _python(tree)
    if sum(e.size for e in entries) > DEFAULT_LIMITS.max_total_source_bytes:
        raise ValueError("Python sources exceed the size limit")
    if any(e.size > DEFAULT_LIMITS.max_source_bytes for e in entries):
        raise ValueError("a Python source file exceeds the size limit")
    blobs = repo.read_blobs(entries)
    return {e.path: blobs[e.oid] for e in entries}


def changes(
    repo: GitRepo, base: str, head: str, old: Mapping[str, TreeEntry], new: Mapping[str, TreeEntry]
) -> dict[str, tuple[bytes | None, bytes | None]]:
    out: dict[str, tuple[bytes | None, bytes | None]] = {}
    for ch in repo.diff(base, head):
        before = old.get(ch.path)
        after = new.get(ch.path)
        left = _blob(repo, before)
        right = _blob(repo, after)
        out[ch.path] = (left, right)
    return out


def _blob(repo: GitRepo, entry: TreeEntry | None) -> bytes | None:
    if entry is None:
        return None
    if not entry.is_regular:
        raise ValueError(f"{entry.path} is not a regular file")
    if entry.size > DEFAULT_LIMITS.max_source_bytes:
        raise ValueError(f"{entry.path} exceeds the size limit")
    return repo.read_blobs([entry])[entry.oid]


def choose(
    rec_doc: Mapping[str, Any],
    base_src: Mapping[str, bytes],
    recorded_src: Mapping[str, bytes],
    changed: Mapping[str, tuple[bytes | None, bytes | None]],
) -> dict[str, Any]:
    """Choose tests for a change. Any error selects the full recorded suite."""
    rec = None
    try:
        rec = cast(Any, Recording)(dict(rec_doc))
        picked = cast(Any, select)(
            cast(Any, Index)(dict(base_src), rec, dict(recorded_src)), dict(changed)
        )
        new = sorted(picked.fresh | picked.whole)
        tests = [
            t
            for t in rec.names(picked.mask)
            if rec.info[next(iter(rec.bit[t]))]["f"] not in picked.whole
        ]
        return {
            "tests": tests,
            "files": sorted(rec.files(picked.mask) | set(new)),
            "new": new,
            "total": len(rec.tests),
            "full": picked.full,
            "why": {k: len(v) for k, v in picked.why.items()},
        }
    except Exception as exc:  # never skip tests because the selector failed
        if rec is None:
            return {
                "tests": [],
                "files": [],
                "new": [],
                "total": 0,
                "full": f"no usable recording: {exc!r}",
                "why": {},
            }
        return {
            "tests": list(rec.tests),
            "files": sorted(rec.byfile),
            "new": [],
            "total": len(rec.tests),
            "full": f"selector error: {exc!r}",
            "why": {},
        }


def targets(choice: Mapping[str, Any]) -> tuple[str, ...] | None:
    """Pytest arguments that run the selection, or None to run the suite as planned."""
    if choice.get("full") or not choice.get("total"):
        return None
    args = tuple(choice["tests"]) + tuple(choice["new"])
    return args or None


def _load(store: LocalStore, ref: Mapping[str, Any]) -> dict[str, Any]:
    raw = (store.run_dir(str(ref["run_id"])) / str(ref["artifact"])).read_bytes()
    if "sha256:" + hashlib.sha256(raw).hexdigest() != ref["digest"]:
        raise ValueError("recording does not match its digest")
    return load_recording(raw)


def find(
    store: LocalStore, repo: GitRepo, rec_key: str, base: str, head: str
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    refs = store.selection_refs(rec_key)
    refs.sort(key=lambda r: r["commit"] != base)
    for ref in refs[:MAX_CANDIDATES]:
        try:
            commit = repo.resolve_commit(str(ref["commit"]))
            if commit == base or repo.is_ancestor(commit, head):
                return ref, _load(store, ref)
        except (ChangeSafetyError, OSError, ValueError, KeyError, TypeError):
            continue
    return None


def predict(
    store: LocalStore, repo: GitRepo, analysis: Analysis, task: Mapping[str, Any]
) -> dict[str, Any]:
    """Selection for this change, using committed trees only."""
    out: dict[str, Any] = {"schema": SCHEMA, "status": "no_baseline"}
    found = find(store, repo, key(analysis, task), analysis.base.commit, analysis.head.commit)
    if found is None:
        return {**out, "detail": "no earlier recording for this history"}
    ref, doc = found
    rec_commit = str(ref["commit"])
    try:
        rec_tree = (
            analysis.base.tree if rec_commit == analysis.base.commit else repo.list_tree(rec_commit)
        )
        base_src = sources(repo, analysis.base.tree)
        recorded = base_src if rec_commit == analysis.base.commit else sources(repo, rec_tree)
        changed = changes(
            repo, analysis.base.commit, analysis.head.commit, analysis.base.tree, analysis.head.tree
        )
        choice = choose(doc, base_src, recorded, changed)
    except Exception as exc:
        return {
            **out,
            "status": "unavailable",
            "detail": f"{type(exc).__name__}: {exc}"[:300],
            "baseline": {"commit": rec_commit, "run_id": ref["run_id"]},
        }
    return {
        **out,
        "status": "compared",
        "baseline": {"commit": rec_commit, "run_id": ref["run_id"]},
        **choice,
    }


def compare(choice: Mapping[str, Any], cases: list[tuple[str, str]]) -> dict[str, Any]:
    selected = set(choice.get("tests", ()))
    new_files = set(choice.get("new", ()))
    failed = [i for i, outcome in cases if outcome in ("failed", "error")]
    missed = [i for i in failed if i not in selected and i.split("::", 1)[0] not in new_files]
    return {"failing": failed, "missed_failures": missed}


def save(
    store: LocalStore, rec_key: str, commit: str, run_id: str, record: Mapping[str, Any]
) -> None:
    art = next(a for a in record["artifacts"] if str(a["path"]).endswith("/sel.json.gz"))
    store.put_selection(
        rec_key,
        commit,
        {
            "commit": commit,
            "run_id": run_id,
            "artifact": art["path"],
            "digest": art["digest"],
            "recorded_at": record["finished_at"],
        },
    )


def report(
    store: LocalStore,
    repo: GitRepo,
    analysis: Analysis,
    task: Mapping[str, Any],
    record: Mapping[str, Any],
    res: ExecutionResult,
    run_id: str,
    mode: str,
    prediction: Mapping[str, Any] | None,
    ran: str,
    persist: bool = True,
) -> dict[str, Any]:
    """Attach the selection report and keep a full-suite recording."""
    out: dict[str, Any] = {
        "schema": SCHEMA,
        "mode": mode,
        "ran": ran,
        "recorded": False,
        **(dict(prediction) if prediction else {"status": "no_baseline"}),
    }
    if ran == "all" and prediction and prediction.get("status") == "compared":
        out.update(compare(prediction, [(c.id, c.outcome) for c in res.cases]))
    if ran != "all" or not complete(res):
        if ran != "all":
            out["recorded"] = False
            out["detail"] = out.get("detail") or "a partial run is not saved as a recording"
        elif not complete(res):
            out["status"] = "unavailable"
            out["detail"] = "the full suite left no complete recording"
        return out
    if not persist:
        out["detail"] = "a worktree run is not saved as a recording"
        return out
    try:
        save(store, key(analysis, task), analysis.head.commit, run_id, record)
    except Exception as exc:
        out["recorded"] = False
        out["detail"] = f"{type(exc).__name__}: {exc}"[:300]
        return out
    return {**out, "recorded": True}

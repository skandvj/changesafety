"""Find, apply, and store usage recordings around a local shadow run."""

import hashlib
import json
from collections import defaultdict
from typing import Any

from changesafety.analysis import usage_fallback as py
from changesafety.analysis.manifest import Manifest, parse_manifest
from changesafety.analysis.pipeline import Analysis
from changesafety.errors import ChangeSafetyError
from changesafety.evidence.canonical import digest
from changesafety.executors.contract import ExecutionResult, Outcome
from changesafety.git.adapter import GitRepo, TreeEntry
from changesafety.limits import DEFAULT_LIMITS
from changesafety.planning import usage
from changesafety.policy.approval import Approval
from changesafety.storage.local import LocalStore

MAX_CANDIDATES = 20


def _key(analysis: Analysis, task: dict[str, Any]) -> str:
    roots = analysis.report["repository"]["root_commits"]
    parts = [usage.USAGE_SCHEMA, roots, task["definition"], task["executor_version"]]
    return digest(parts).removeprefix("sha256:")


def _load(store: LocalStore, ref: dict[str, Any]) -> dict[str, Any]:
    raw = (store.run_dir(ref["run_id"]) / ref["artifact"]).read_bytes()
    if "sha256:" + hashlib.sha256(raw).hexdigest() != ref["digest"]:
        raise ValueError("recording does not match its digest")
    return usage.validate(json.loads(raw))


def _find(store: LocalStore, repo: GitRepo, key: str, base: str,
          head: str) -> tuple[dict[str, Any], dict[str, Any]] | None:  # fmt: skip
    refs = store.usage_refs(key)
    refs.sort(key=lambda r: r["commit"] != base)  # stable: the base commit comes first
    for ref in refs[:MAX_CANDIDATES]:
        try:
            commit = repo.resolve_commit(ref["commit"])
            if commit == base or repo.is_ancestor(commit, head):
                return ref, _load(store, ref)
        except (ChangeSafetyError, OSError, ValueError, KeyError, TypeError):
            continue  # a damaged or orphaned recording is the same as none
    return None


def _rules(repo: GitRepo, sides: list[tuple[Manifest, dict[str, TreeEntry]]],
           tests: list[str]) -> usage.Rules:  # fmt: skip
    def static() -> tuple[dict[str, frozenset[str]], frozenset[str]]:
        deps: dict[str, set[str]] = defaultdict(set)
        known: set[str] = set()
        for manifest, tree in sides:
            paths = py.wanted(tree, manifest, tests)
            entries = [tree[p] for p in paths]
            if sum(e.size for e in entries) > DEFAULT_LIMITS.max_total_source_bytes:
                return {}, frozenset()
            links = py.static_links(manifest, tree, repo.read_blobs(entries), paths)
            for k, v in links.dependents.items():
                deps[k] |= v
            known |= links.known
        return {k: frozenset(v) for k, v in deps.items()}, frozenset(known)

    return usage.Rules(py.is_source, py.is_config, py.scope_of, static)


def _complete(res: ExecutionResult) -> bool:
    """Whether every collected test had its chance to run."""
    if "usage.json" not in res.files or not res.cases or res.collected < 1:
        return False
    if res.outcome in (Outcome.SUCCESS, Outcome.TEST_FAILED):
        return res.exit_code in (0, 1)
    return res.outcome == Outcome.UNSUPPORTED and res.exit_code == 0 and (
        "not run to a pass" in res.reason or res.reason == "no test passed")  # fmt: skip


def report(
    store: LocalStore, repo: GitRepo, analysis: Analysis, approval: Approval,
    task: dict[str, Any], record: dict[str, Any], res: ExecutionResult, run_id: str,
    manifest_path: str,
) -> dict[str, Any]:  # fmt: skip
    """Compare what earlier usage predicted with this run, then keep this run's usage."""
    key = _key(analysis, task)
    head = analysis.head
    out: dict[str, Any] = {"schema": usage.USAGE_SCHEMA, "advisory": True, "recorded": False}
    if not _complete(res):
        return {
            **out,
            "status": "unavailable",
            "detail": "the full suite left no complete recording",
        }

    found = _find(store, repo, key, analysis.base.commit, head.commit)
    if found is None:
        out |= {"status": "no_baseline", "detail": "no earlier recording for this history"}
    else:
        ref, doc = found
        old = analysis.base.tree if ref["commit"] == analysis.base.commit else (
            repo.list_tree(ref["commit"]))  # fmt: skip
        entry = old[manifest_path]
        before = parse_manifest(repo.read_blobs([entry])[entry.oid])
        changes = repo.diff(ref["commit"], head.commit)
        prediction = usage.predict(
            doc, changes, old, head.tree, (before, head.manifest), manifest_path,
            approval.ignored_docs, _rules(repo, [(before, old), (head.manifest, head.tree)],
                                          list(doc["tests"])),
        )  # fmt: skip
        out |= {
            "status": "compared",
            "baseline": {"commit": ref["commit"], "run_id": ref["run_id"]},
            **usage.compare(prediction, doc, [(c.path, c.outcome) for c in res.cases]),
        }

    art = next(a for a in record["artifacts"] if a["path"].endswith("/usage.json"))
    ref = {"commit": head.commit, "run_id": run_id, "artifact": art["path"],
           "digest": art["digest"], "recorded_at": record["finished_at"]}  # fmt: skip
    _load(store, ref)
    store.put_usage(key, head.commit, ref)
    return {**out, "recorded": True}

"""Predict which test files a change needs from usage recorded by an earlier run.

The prediction is advisory. It never changes a plan, what runs, or a verdict.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from changesafety.analysis.ignore import ineligibility
from changesafety.analysis.manifest import Manifest
from changesafety.analysis.ownership import input_patterns, owners
from changesafety.analysis.paths import matches
from changesafety.git.adapter import RawChange, TreeEntry

USAGE_SCHEMA = "changesafety.usage/v1"
MAX_REASONS = 3


@dataclass(frozen=True)
class Rules:
    """Language-specific facts, supplied by an adapter."""

    is_source: Callable[[str], bool]
    is_config: Callable[[str], bool]
    scope_of: Callable[[str], str | None]
    # () -> (file -> static dependents, parsed files). Called at most once, lazily.
    static: Callable[[], tuple[Mapping[str, frozenset[str]], frozenset[str]]]


def _strs(v: Any) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ValueError("expected a list of strings")
    return v


def validate(doc: Any) -> dict[str, Any]:
    """Check the shape of a recording. Raises ValueError when malformed."""
    if not isinstance(doc, dict) or not isinstance(doc.get("tests"), dict):
        raise ValueError("malformed recording")
    if not isinstance(doc.get("imports"), dict):
        raise ValueError("malformed recording")
    for t in doc["tests"].values():
        if not isinstance(t, dict) or type(t.get("tests")) is not int:
            raise ValueError("malformed recording")
        if type(t.get("spawned")) is not bool or type(t.get("failed")) is not bool:
            raise ValueError("malformed recording")
        _strs(t.get("uses"))
    for v in doc["imports"].values():
        _strs(v)
    _strs(doc.get("global"))
    _strs(doc.get("loaded"))
    return doc


def _closure(start: Iterable[str], out: Mapping[str, Iterable[str]]) -> set[str]:
    seen = set(start)
    todo = list(seen)
    while todo:
        for d in out.get(todo.pop(), ()):
            if d not in seen:
                seen.add(d)
                todo.append(d)
    return seen


def _ignored(path: str, entries: list[TreeEntry], manifests: Iterable[Manifest],
             approved: tuple[str, ...]) -> bool:  # fmt: skip
    if not any(matches(p, path) for p in approved):
        return False
    for m in manifests:
        if not any(matches(p, path) for p in m.ignored_paths):
            return False
        pats = input_patterns(m) + (m.full_suite.inputs if m.full_suite else ())
        claimed = bool(owners(m, path)) or any(matches(p, path) for p in pats)
        if ineligibility(path, entries, claimed) is not None:
            return False
    return True


def predict(
    usage: Mapping[str, Any], changes: Iterable[RawChange], old: Mapping[str, TreeEntry],
    new: Mapping[str, TreeEntry], manifests: tuple[Manifest, ...], manifest_path: str,
    approved_docs: tuple[str, ...], rules: Rules,
) -> dict[str, Any]:  # fmt: skip
    tests: Mapping[str, Any] = usage["tests"]
    users: dict[str, set[str]] = defaultdict(set)
    for t, u in tests.items():
        users[t].add(t)
        for f in u["uses"]:
            users[f].add(t)
    importers: dict[str, set[str]] = defaultdict(set)
    for owner, used in usage["imports"].items():
        for f in used:
            importers[f].add(owner)
    everywhere = set(usage["global"])

    chosen: dict[str, list[dict[str, str]]] = defaultdict(list)
    everything: list[dict[str, str]] = []
    handled: list[dict[str, Any]] = []
    static: list[tuple[Mapping[str, frozenset[str]], frozenset[str]]] = []

    def pick(files: Iterable[str], kind: str, path: str) -> int:
        n = 0
        for t in sorted(files):
            if t in new:
                chosen[t].append({"kind": kind, "path": path})
                n += 1
        return n

    def note(path: str, how: str, n: int = 0) -> None:
        handled.append({"path": path, "how": how, "test_files": n})
        if how in _ALL:
            everything.append({"kind": how, "path": path})

    def through(files: set[str]) -> set[str]:
        return set().union(*(users.get(f, set()) for f in files))

    def scoped(files: Iterable[str]) -> set[str]:
        out: set[str] = set()
        for f in files:
            if (scope := rules.scope_of(f)) is not None:
                out |= {t for t in tests if t.startswith(scope)}
        return out

    relevant = False
    for ch in changes:
        p = ch.path
        entries = [tree[p] for tree in (old, new) if p in tree]
        if p == manifest_path:
            note(p, "manifest_changed")
        elif _ignored(p, entries, manifests, approved_docs):
            note(p, "ignored_docs")
            continue
        elif any(matches(pat, p) for m in manifests for s in m.shared_inputs for pat in s.paths):
            note(p, "shared_input_changed")
        elif rules.is_config(p):
            note(p, "config_changed")
        elif rules.scope_of(p) is not None:
            note(p, "test_setup_changed", pick(scoped([p]) | users.get(p, set()),
                                               "test_setup_changed", p))  # fmt: skip
        else:
            reached = _closure([p], importers)
            if reached & everywhere:
                note(p, "used_outside_tests")
            elif p in users:
                note(p, "recorded", pick(through(reached), "recorded", p))
            elif not rules.is_source(p):
                note(p, "unrecorded_file")
            else:
                if not static:
                    static.append(rules.static())
                deps, known = static[0]
                affected = _closure(reached, deps)
                affected = _closure(affected, importers)
                found = through(affected) | scoped(affected)
                if p not in known:
                    note(p, "unanalyzed_source")
                elif affected & everywhere:
                    note(p, "used_outside_tests")
                elif found:
                    note(p, "static_fallback", pick(found, "static_fallback", p))
                elif ch.status == "added":
                    # Whatever newly imports it has changed too, and new tests are selected.
                    note(p, "added_source")
                else:
                    note(p, "no_known_users")
        relevant = True

    for t, u in sorted(tests.items()):
        if u["failed"]:
            pick([t], "failed_before", t)
        if relevant and u["spawned"]:
            pick([t], "starts_processes", t)

    live = sorted(t for t in tests if t in new)
    if everything:
        for t in live:
            chosen[t].insert(0, everything[0])
    return {
        "all": bool(everything),
        "all_reasons": everything,
        "changes": handled,
        "selected": {t: chosen[t][:MAX_REASONS] for t in sorted(chosen)},
    }


_ALL = frozenset({"manifest_changed", "shared_input_changed", "config_changed",
                  "used_outside_tests", "unrecorded_file", "unanalyzed_source",
                  "no_known_users"})  # fmt: skip


def compare(prediction: Mapping[str, Any], usage: Mapping[str, Any] | None,
            cases: Iterable[tuple[str, str]]) -> dict[str, Any]:  # fmt: skip
    """Score a prediction against the (test file, outcome) pairs of the full run."""
    counts: dict[str, int] = defaultdict(int)
    failing: set[str] = set()
    for path, outcome in cases:
        counts[path] += 1
        if outcome in ("failed", "error"):
            failing.add(path)
    selected = dict(prediction["selected"])
    if usage is not None:
        for t in counts:
            if t not in usage["tests"]:
                selected.setdefault(t, [{"kind": "not_recorded", "path": t}])
    if prediction["all"]:
        for t in counts:
            selected.setdefault(t, list(prediction["all_reasons"][:1]))
    selected = {t: r for t, r in sorted(selected.items()) if t in counts}
    return {
        **prediction,
        "selected": selected,
        "selected_files": len(selected),
        "total_files": len(counts),
        "selected_tests": sum(counts[t] for t in selected),
        "total_tests": sum(counts.values()),
        "failing_files": sorted(failing),
        "missed_files": sorted(failing - selected.keys()),
    }

"""External approval policy. Lives outside the analyzed repository."""

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from changesafety.analysis.manifest import _Reader, load_yaml
from changesafety.errors import ConfigError
from changesafety.evidence.canonical import digest
from changesafety.limits import DEFAULT_LIMITS

_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
FULL_SUITE = "@full-suite"


@dataclass(frozen=True)
class Retirement:
    """Approves removing or changing one exact base definition of a check."""

    check: str
    definition: str
    replacement: str | None = None


@dataclass(frozen=True)
class Approval:
    policy_version: str
    root_commits: tuple[str, ...]
    trust: str  # attested | protected_ref
    protected_ref: str | None
    mode: str  # shadow | selected
    test_selection: str  # shadow | selected
    checks: dict[str, str]
    full_suite: str | None = None
    retirements: tuple[Retirement, ...] = ()
    retired_components: tuple[str, ...] = ()
    scope_changes: tuple[str, ...] = ()  # manifest-change digests accepted as-is
    fallback_coverage: dict[str, tuple[str, ...]] = field(default_factory=dict)
    ignored_docs: tuple[str, ...] = ()
    allow_no_diff: bool = False
    allow_docs_only: bool = False
    allowed_skips: dict[str, tuple[str, ...]] = field(default_factory=dict)
    max_timeout_seconds: int = 3600

    @property
    def digest(self) -> str:
        return digest(self)

    def retires(self, check: str, definition: str) -> Retirement | None:
        return next(
            (r for r in self.retirements if r.check == check and r.definition == definition), None
        )


def _match(r: _Reader, value: Any, rx: re.Pattern[str], what: str) -> str:
    text = r.text(value, what)
    if not rx.fullmatch(text):
        raise ConfigError(f"{what}: malformed value {text[:80]!r}")
    return text


def _flag(value: Any, what: str) -> bool:
    if type(value) is not bool:
        raise ConfigError(f"{what} must be true or false")
    return value


def _choice(value: Any, options: tuple[str, ...], what: str) -> str:
    if value not in options:
        raise ConfigError(f"{what} must be one of {', '.join(options)}")
    return str(value)


def parse_approval(data: bytes) -> Approval:
    r = _Reader(DEFAULT_LIMITS)
    try:
        return _parse(r, load_yaml(data))
    except ConfigError as exc:
        raise ConfigError(f"approval policy: {exc}") from None


def _parse(r: _Reader, raw: Any) -> Approval:
    d = r.mapping(
        raw, "approval", {"version", "policy_version", "root_commits", "trust", "checks"},
        {"protected_ref", "mode", "test_selection", "full_suite", "retirements",
         "retired_components", "scope_changes", "fallback_coverage", "ignored_docs",
         "no_checks", "allowed_skips", "max_timeout_seconds"},
    )  # fmt: skip
    if type(d["version"]) is not int or d["version"] != 1:
        raise ConfigError(f"unsupported approval version {str(d['version'])[:20]!r}; supported: 1")
    trust = _choice(d["trust"], ("attested", "protected_ref"), "trust")
    ref = None
    if trust == "protected_ref":
        ref = r.text(d.get("protected_ref"), "protected_ref")
        if not ref.startswith("refs/"):
            raise ConfigError("protected_ref must be a fully qualified ref such as refs/heads/main")
    elif "protected_ref" in d:
        raise ConfigError("protected_ref is only valid with trust: protected_ref")

    def ids(key: str) -> tuple[str, ...]:
        return r.unique([r.ident(v, key) for v in r.seq(d.get(key, []), key)], key)

    retirements = []
    for raw_ret in r.seq(d.get("retirements", []), "retirements"):
        x = r.mapping(raw_ret, "retirements", {"check", "definition"}, {"replacement"})
        retirements.append(Retirement(
            r.ident(x["check"], "retirements.check"),
            _match(r, x["definition"], _DIGEST, "retirements.definition"),
            r.ident(x["replacement"], "retirements.replacement") if x.get("replacement") else None,
        ))  # fmt: skip
    nc = r.mapping(d.get("no_checks", {}), "no_checks", set(), {"allow_no_diff", "allow_docs_only"})
    skips = d.get("allowed_skips", {})
    if not isinstance(skips, dict):
        raise ConfigError("allowed_skips must be a mapping")
    return Approval(
        policy_version=r.text(d["policy_version"], "policy_version"),
        root_commits=r.unique(
            [_match(r, v, _OID, "root_commits")
             for v in r.seq(d["root_commits"], "root_commits", nonempty=True)], "root_commits"),
        trust=trust,
        protected_ref=ref,
        mode=_choice(d.get("mode", "shadow"), ("shadow", "selected"), "mode"),
        test_selection=_choice(
            d.get("test_selection", "shadow"), ("shadow", "selected"), "test_selection"
        ),
        checks={k: _match(r, v, _DIGEST, f"checks.{k}")
                for k, v in sorted(r.table(d["checks"], "checks").items())},
        full_suite=_match(r, d["full_suite"], _DIGEST, "full_suite") if "full_suite" in d else None,
        retirements=tuple(sorted(retirements, key=lambda x: (x.check, x.definition))),
        retired_components=ids("retired_components"),
        scope_changes=r.unique([_match(r, v, _DIGEST, "scope_changes")
                                for v in r.seq(d.get("scope_changes", []), "scope_changes")],
                               "scope_changes"),
        fallback_coverage={
            k: r.unique([r.ident(c, k) for c in r.seq(v, k, nonempty=True)], k)
            for k, v in sorted(r.table(d.get("fallback_coverage", {}), "fallback_coverage").items())
        },
        ignored_docs=r.patterns(d.get("ignored_docs", []), "ignored_docs"),
        allow_no_diff=_flag(nc.get("allow_no_diff", False), "allow_no_diff"),
        allow_docs_only=_flag(nc.get("allow_docs_only", False), "allow_docs_only"),
        allowed_skips={
            k if k == FULL_SUITE else r.ident(k, "allowed_skips"):
                r.unique([r.text(t, k) for t in r.seq(v, k)], k)
            for k, v in sorted(skips.items())
        },
        max_timeout_seconds=r.timeout(d.get("max_timeout_seconds", 3600), "max_timeout_seconds"),
    )  # fmt: skip


def ensure_outside(path: Path, repo: Path, what: str) -> Path:
    resolved, root = path.resolve(), repo.resolve()
    inside = resolved == root or root in resolved.parents
    if not inside and root.exists():  # catch case variants on case-insensitive volumes
        inside = any(p.exists() and p.samefile(root) for p in (resolved, *resolved.parents))
    if inside:
        raise ConfigError(f"{what} must be outside the repository: {path}")
    return resolved


def load_approval(path: Path, repo: Path) -> Approval:
    resolved = ensure_outside(path, repo, "approval policy")
    try:
        with resolved.open("rb") as f:
            return parse_approval(f.read(1_000_000))
    except OSError as exc:
        raise ConfigError(
            f"cannot read approval policy: {exc}. "
            "Create one with: changesafety approval-template > ../approval.yaml"
        ) from None

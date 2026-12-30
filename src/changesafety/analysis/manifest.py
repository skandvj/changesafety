"""Manifest schema v1. The manifest is untrusted data and grants no permission."""

import keyword
import re
import unicodedata
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Any

import yaml

from changesafety.analysis.paths import under, validate_pattern, validate_rel_path
from changesafety.errors import ConfigError
from changesafety.evidence.canonical import digest
from changesafety.limits import DEFAULT_LIMITS, Limits

DEFAULT_MANIFEST_PATH = "changesafety.yaml"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
SUPPORTED_VERSIONS = (1, 2)
ARTIFACT_TYPES = frozenset(
    {"source", "script", "test", "schema", "build", "config", "migration", "infra",
     "documentation", "data"}
)  # fmt: skip
# Only relations that read naturally as "dependent depends on target".
DECLARABLE_RELATIONS = frozenset({"DEPENDS_ON", "SOURCES", "INVOKES", "USES_SCHEMA"})


@dataclass(frozen=True)
class Component:
    paths: tuple[str, ...]
    checks: tuple[str, ...]


@dataclass(frozen=True)
class Check:
    executor: str
    args: tuple[str, ...]
    inputs: tuple[str, ...]
    depends_on: tuple[str, ...]
    timeout_seconds: int
    required: bool
    label: str | None
    environment: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FullSuite:
    executor: str
    args: tuple[str, ...]
    inputs: tuple[str, ...]
    timeout_seconds: int
    covers_checks: tuple[str, ...]


@dataclass(frozen=True)
class SharedInput:
    paths: tuple[str, ...]
    checks: tuple[str, ...] | None  # None means every declared check


@dataclass(frozen=True, order=True)
class DeclaredDependency:
    dependent: str
    target: str


@dataclass(frozen=True)
class AnalyzerConfig:
    roots: tuple[str, ...]
    external_imports: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArtifactRule:
    paths: tuple[str, ...]
    type: str | None
    language: str | None
    declared: bool  # the manifest author asserts dependencies are fully declared


@dataclass(frozen=True, order=True)
class ArtifactDependency:
    dependent: str
    target: str
    relation: str


@dataclass(frozen=True)
class Manifest:
    version: int
    python_roots: tuple[str, ...]
    external_imports: tuple[str, ...] = ()
    ignored_paths: tuple[str, ...] = ()
    shared_inputs: tuple[SharedInput, ...] = ()
    component_dependencies: tuple[DeclaredDependency, ...] = ()
    components: dict[str, Component] = field(default_factory=dict)
    checks: dict[str, Check] = field(default_factory=dict)
    full_suite: FullSuite | None = None
    policy: dict[str, str] = field(default_factory=dict)
    analyzers: dict[str, AnalyzerConfig] = field(default_factory=dict)
    artifacts: tuple[ArtifactRule, ...] = ()
    artifact_dependencies: tuple[ArtifactDependency, ...] = ()

    @property
    def digest(self) -> str:
        return digest(self)


def is_identifier(name: str) -> bool:
    return name.isidentifier() and not keyword.iskeyword(name)


# -- YAML -----------------------------------------------------------------


class _StrictLoader(yaml.SafeLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[Any] = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str):
                raise ConfigError(
                    f"manifest key must be a string (line {key_node.start_mark.line + 1})"
                )
            if key in seen:
                raise ConfigError(f"duplicate manifest key {key!r}")
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def _load_yaml(data: bytes, limits: Limits) -> Any:
    if len(data) > limits.max_manifest_bytes:
        raise ConfigError("manifest exceeds the size limit")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError("manifest is not valid UTF-8") from None
    try:
        depth = 0
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None):
                raise ConfigError("YAML anchors and aliases are not allowed in the manifest")
            if getattr(event, "tag", None):
                raise ConfigError("explicit YAML tags are not allowed in the manifest")
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > limits.max_yaml_depth:
                    raise ConfigError("manifest is nested too deeply")
            elif isinstance(event, yaml.CollectionEndEvent):
                depth -= 1
        return yaml.load(text, Loader=_StrictLoader)
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid manifest YAML: {str(exc)[:300]}") from None
    except (ValueError, RecursionError, OverflowError) as exc:
        raise ConfigError(f"invalid manifest YAML value: {str(exc)[:200]}") from None


# -- field validation -----------------------------------------------------


class _Reader:
    def __init__(self, limits: Limits) -> None:
        self.limits = limits

    def mapping(
        self,
        value: Any,
        what: str,
        required: AbstractSet[str],
        optional: AbstractSet[str] = frozenset(),
    ) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ConfigError(f"{what} must be a mapping")
        if missing := required - value.keys():
            raise ConfigError(f"{what}: missing {', '.join(sorted(missing))}")
        if extra := value.keys() - required - optional:
            raise ConfigError(f"{what}: unknown field(s) {', '.join(sorted(extra))}")
        return value

    def table(self, value: Any, what: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ConfigError(f"{what} must be a mapping")
        self._count(len(value), what)
        for key in value:
            self.ident(key, what)
        return value

    def _count(self, n: int, what: str) -> None:
        if n > self.limits.max_manifest_items:
            raise ConfigError(f"{what} has too many entries")

    def seq(self, value: Any, what: str, *, nonempty: bool = False) -> list[Any]:
        if not isinstance(value, list):
            raise ConfigError(f"{what} must be a list")
        self._count(len(value), what)
        if nonempty and not value:
            raise ConfigError(f"{what} must not be empty")
        return value

    def text(self, value: Any, what: str) -> str:
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{what} must be a non-empty string")
        if len(value) > 1024 or any(ord(c) < 0x20 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ConfigError(f"{what}: string is too long or has unsupported characters")
        return value

    def ident(self, value: Any, what: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ConfigError(f"{what}: invalid identifier {str(value)[:80]!r}")
        return value

    def unique(self, items: list[Any], what: str) -> tuple[Any, ...]:
        if len(set(items)) != len(items):
            raise ConfigError(f"{what} contains duplicates")
        return tuple(sorted(items))

    def patterns(self, value: Any, what: str) -> tuple[str, ...]:
        items = [
            validate_pattern(self.text(v, what), what, self.limits) for v in self.seq(value, what)
        ]
        return self.unique(items, what)

    def refs(self, value: Any, what: str, known: dict[str, Any]) -> tuple[str, ...]:
        items = [self.ref(v, what, known) for v in self.seq(value, what)]
        return self.unique(items, what)

    def ref(self, value: Any, what: str, known: dict[str, Any]) -> str:
        name = self.ident(value, what)
        if name not in known:
            raise ConfigError(f"{what}: unknown reference {name!r}")
        return name

    def args(self, value: Any, what: str) -> tuple[str, ...]:
        return tuple(self.text(v, what) for v in self.seq(value, what))  # order matters

    def timeout(self, value: Any, what: str) -> int:
        if type(value) is not int or not 0 < value <= 86_400:
            raise ConfigError(f"{what} must be an integer between 1 and 86400")
        return value


def _roots(r: _Reader, value: Any, what: str) -> tuple[str, ...]:
    roots = r.unique(
        [
            v if v == "." else validate_rel_path(r.text(v, what), what, r.limits)
            for v in r.seq(value, what, nonempty=True)
        ],
        what,
    )
    for a in roots:
        if "*" in a or "?" in a:
            raise ConfigError(f"{what} entries are directories, not globs: {a!r}")
        for b in roots:
            if a != b and under(a, b) is not None:
                raise ConfigError(f"{what} overlap: {a!r} contains {b!r}")
    return roots


def _exact_path(r: _Reader, value: Any, what: str) -> str:
    path = validate_rel_path(r.text(value, what), what, r.limits)
    if "*" in path or "?" in path:
        raise ConfigError(f"{what}: expected an exact path, got glob {path!r}")
    return path


def _v2_sections(
    r: _Reader, doc: dict[str, Any]
) -> tuple[dict[str, AnalyzerConfig], tuple[ArtifactRule, ...], tuple[ArtifactDependency, ...]]:
    analyzers = {}
    for name, raw in sorted(r.table(doc.get("analyzers", {}), "analyzers").items()):
        w = f"analyzers.{name}"
        a = r.mapping(raw, w, {"roots"}, {"external_imports"})
        ext = [r.text(v, w) for v in r.seq(a.get("external_imports", []), w)]
        analyzers[name] = AnalyzerConfig(_roots(r, a["roots"], f"{w}.roots"), r.unique(ext, w))

    rules = []
    for raw in r.seq(doc.get("artifacts", []), "artifacts"):
        a = r.mapping(raw, "artifacts", {"paths"}, {"type", "language", "coverage"})
        r.seq(a["paths"], "artifacts.paths", nonempty=True)
        kind = a.get("type")
        if "type" in a and (not isinstance(kind, str) or kind not in ARTIFACT_TYPES):
            raise ConfigError(f"artifacts.type must be one of {sorted(ARTIFACT_TYPES)}")
        if a.get("coverage", "declared") != "declared":
            raise ConfigError("artifacts.coverage must be 'declared' when present")
        lang = r.ident(a["language"], "artifacts.language") if "language" in a else None
        rules.append(
            ArtifactRule(r.patterns(a["paths"], "artifacts.paths"), kind, lang, "coverage" in a)
        )

    deps = []
    w = "artifact_dependencies"
    for raw in r.seq(doc.get(w, []), w):
        d = r.mapping(raw, w, {"dependent", "target"}, {"relation"})
        rel = d.get("relation", "DEPENDS_ON")
        if not isinstance(rel, str) or rel not in DECLARABLE_RELATIONS:
            raise ConfigError(f"{w}.relation must be one of {sorted(DECLARABLE_RELATIONS)}")
        dep = ArtifactDependency(
            _exact_path(r, d["dependent"], w), _exact_path(r, d["target"], w), rel
        )
        if dep.dependent == dep.target:
            raise ConfigError(f"{w}: {dep.dependent!r} depends on itself")
        deps.append(dep)
    # Rule order is significant: the first matching rule wins.
    return analyzers, tuple(rules), r.unique(deps, w)


def load_yaml(data: bytes, limits: Limits = DEFAULT_LIMITS) -> Any:
    return _load_yaml(data, limits)


def parse_manifest(data: bytes, limits: Limits = DEFAULT_LIMITS) -> Manifest:
    r = _Reader(limits)
    raw_doc = _load_yaml(data, limits)
    version = raw_doc.get("version") if isinstance(raw_doc, dict) else None
    if (
        isinstance(raw_doc, dict)
        and "version" in raw_doc
        and (type(version) is not int or version not in SUPPORTED_VERSIONS)
    ):
        raise ConfigError(f"unsupported manifest version {str(version)[:20]!r}; supported: 1, 2")
    common = {"ignored_paths", "shared_inputs", "component_dependencies", "full_suite", "policy"}
    analyzers: dict[str, AnalyzerConfig] = {}
    rules: tuple[ArtifactRule, ...] = ()
    art_deps: tuple[ArtifactDependency, ...] = ()
    if version == 2:
        doc = dict(
            r.mapping(
                raw_doc,
                "manifest",
                {"version", "components", "checks"},
                common | {"analyzers", "artifacts", "artifact_dependencies"},
            )
        )
        analyzers, rules, art_deps = _v2_sections(r, doc)
        py = analyzers.get("python", AnalyzerConfig(()))
        roots: tuple[str, ...] = py.roots
        doc["external_imports"] = list(py.external_imports)
    else:
        doc = r.mapping(raw_doc, "manifest", {"version", "python_roots", "components", "checks"},
                        common | {"external_imports"})  # fmt: skip
        roots = _roots(r, doc["python_roots"], "python_roots")

    externals = []
    for v in r.seq(doc.get("external_imports", []), "external_imports"):
        name = r.text(v, "external_imports")
        if not all(is_identifier(p) for p in name.split(".")):
            raise ConfigError(
                f"external_imports: {name!r} is not an import name "
                "(use the name written after 'import', e.g. 'yaml')"
            )
        externals.append(unicodedata.normalize("NFKC", name))

    raw_checks = r.table(doc["checks"], "checks")
    checks: dict[str, Check] = {}
    for cid, raw in raw_checks.items():
        w = f"checks.{cid}"
        c = r.mapping(
            raw, w, {"executor", "args", "inputs", "timeout_seconds", "required"},
            {"depends_on", "label"} | ({"environment"} if version == 2 else set()),
        )  # fmt: skip
        if type(c["required"]) is not bool:
            raise ConfigError(f"{w}.required must be true or false")
        deps = r.refs(c.get("depends_on", []), f"{w}.depends_on", raw_checks)
        if cid in deps:
            raise ConfigError(f"{w} depends on itself")
        checks[cid] = Check(
            executor=r.ident(c["executor"], f"{w}.executor"),
            args=r.args(c["args"], f"{w}.args"),
            inputs=r.patterns(c["inputs"], f"{w}.inputs"),
            depends_on=deps,
            timeout_seconds=r.timeout(c["timeout_seconds"], f"{w}.timeout_seconds"),
            required=c["required"],
            label=r.text(c["label"], f"{w}.label") if "label" in c else None,
            environment={
                k: r.text(v, f"{w}.environment.{k}")
                for k, v in sorted(r.table(c.get("environment", {}), f"{w}.environment").items())
            },
        )

    raw_components = r.table(doc["components"], "components")
    components: dict[str, Component] = {}
    for cid, raw in raw_components.items():
        w = f"components.{cid}"
        c = r.mapping(raw, w, {"paths", "checks"})
        components[cid] = Component(
            r.patterns(c["paths"], f"{w}.paths"), r.refs(c["checks"], f"{w}.checks", checks)
        )

    declared = []
    for raw in r.seq(doc.get("component_dependencies", []), "component_dependencies"):
        w = "component_dependencies"
        d = r.mapping(raw, w, {"dependent", "target"})
        dep = DeclaredDependency(
            r.ref(d["dependent"], w, components), r.ref(d["target"], w, components)
        )
        if dep.dependent == dep.target:
            raise ConfigError(f"{w}: {dep.dependent!r} depends on itself")
        declared.append(dep)

    shared = []
    for raw in r.seq(doc.get("shared_inputs", []), "shared_inputs"):
        s = r.mapping(raw, "shared_inputs", {"paths"}, {"checks"})
        r.seq(s["paths"], "shared_inputs.paths", nonempty=True)
        scope = None
        if "checks" in s:
            r.seq(s["checks"], "shared_inputs.checks", nonempty=True)
            scope = r.refs(s["checks"], "shared_inputs.checks", checks)
        shared.append(SharedInput(r.patterns(s["paths"], "shared_inputs.paths"), scope))
    if len(set(shared)) != len(shared):
        raise ConfigError("shared_inputs contains duplicates")

    suite = None
    if "full_suite" in doc:
        w = "full_suite"
        f = r.mapping(
            doc[w], w, {"executor", "args", "inputs", "timeout_seconds"}, {"covers_checks"}
        )
        suite = FullSuite(
            r.ident(f["executor"], f"{w}.executor"),
            r.args(f["args"], f"{w}.args"),
            r.patterns(f["inputs"], f"{w}.inputs"),
            r.timeout(f["timeout_seconds"], f"{w}.timeout_seconds"),
            r.refs(f.get("covers_checks", []), f"{w}.covers_checks", checks),
        )

    policy = {
        k: r.text(v, f"policy.{k}") for k, v in r.table(doc.get("policy", {}), "policy").items()
    }

    return Manifest(
        version=int(doc["version"]),
        python_roots=roots,
        external_imports=r.unique(externals, "external_imports"),
        ignored_paths=r.patterns(doc.get("ignored_paths", []), "ignored_paths"),
        shared_inputs=tuple(sorted(shared, key=lambda s: (s.paths, s.checks or ()))),
        component_dependencies=r.unique(declared, "component_dependencies"),
        components=dict(sorted(components.items())),
        checks=dict(sorted(checks.items())),
        full_suite=suite,
        policy=dict(sorted(policy.items())),
        analyzers=analyzers
        if version == 2
        else {"python": AnalyzerConfig(roots, tuple(sorted(externals)))},
        artifacts=rules,
        artifact_dependencies=art_deps,
    )

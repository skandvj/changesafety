"""Immutable graph records. An edge source -> target means source depends on target.

Only `Edge` records propagate impact. Ownership, validation, and execution
prerequisites are modeled separately (see docs/graph-semantics.md).
"""

from dataclasses import dataclass
from enum import StrEnum

from changesafety.evidence.canonical import digest


class Resolution(StrEnum):
    """How a relationship was established. Analysis produces STATIC and DECLARED."""

    STATIC = "static"
    DECLARED = "declared"
    INFERRED = "inferred"
    OBSERVED = "observed"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, order=True)
class Gap:
    """Something the analysis could not establish. Status is always UNKNOWN."""

    kind: str
    path: str
    line: int
    detail: str
    status: str = "UNKNOWN"


@dataclass(frozen=True, order=True)
class ModuleNode:
    path: str  # stable identity across revisions
    name: str  # analyzer-specific logical name, or "" when there is none
    is_package: bool
    blob: str
    parsed: bool
    components: tuple[str, ...]


@dataclass(frozen=True, order=True)
class Edge:
    source: str  # path of the dependent module
    target: str  # path of the dependency
    kind: str  # import | from_import | submodule | star_submodule | package_init
    line: int  # 0 for the implicit edge from a module to its own parent packages
    statement: str
    context: tuple[str, ...] = ()
    conditional: bool = False
    relation: str = "IMPORTS"
    resolution: str = "static"
    analyzer: str = ""  # "name@version"; stamped by the registry


# Generic name for the same record. `ModuleNode` is kept for existing callers.
ArtifactNode = ModuleNode


@dataclass(frozen=True, order=True)
class ExternalImport:
    source: str
    module: str
    origin: str  # stdlib | declared
    line: int
    conditional: bool
    analyzer: str = ""


@dataclass(frozen=True)
class Snapshot:
    modules: tuple[ModuleNode, ...]
    edges: tuple[Edge, ...]
    external: tuple[ExternalImport, ...]
    gaps: tuple[Gap, ...]

    def digest(self, salt: object) -> str:
        return digest({"context": salt, "graph": self})

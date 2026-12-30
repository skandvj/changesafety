"""Adapter exposing the existing Python AST analysis through ArtifactAnalyzer."""

import sys
from collections.abc import Mapping

from changesafety.analysis.analyzers import AnalysisContext, AnalyzerRegistry
from changesafety.analysis.resolve import build_snapshot, eligible_sources
from changesafety.git.adapter import TreeEntry
from changesafety.graph.model import Snapshot


class PythonAnalyzer:
    name = "python"
    # Accepted syntax and the stdlib list depend on the host interpreter.
    version = f"1.1+py{sys.version_info.major}.{sys.version_info.minor}"
    languages = frozenset({"python"})

    def select(self, ctx: AnalysisContext) -> list[TreeEntry]:
        return eligible_sources(ctx.manifest, ctx.tree)

    def analyze(self, ctx: AnalysisContext, blobs: Mapping[str, bytes]) -> Snapshot:
        return build_snapshot(ctx.manifest, ctx.tree, blobs, ctx.limits)


def default_registry() -> AnalyzerRegistry:
    return AnalyzerRegistry([PythonAnalyzer()])

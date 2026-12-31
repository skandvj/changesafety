"""Shared command-line helpers."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from changesafety.errors import InputError


def approval_file(path: Path | None) -> Path:
    """Resolve the approval file from a flag or CHANGESAFETY_APPROVAL."""
    if path is not None:
        return path
    env = os.environ.get("CHANGESAFETY_APPROVAL")
    if env:
        return Path(env)
    raise InputError(
        "missing approval file: pass --approval FILE or set CHANGESAFETY_APPROVAL. "
        "First time: changesafety approval-template > ../approval.yaml"
    )


def want_color(*, no_color: bool = False) -> bool:
    """Color only when a person is looking at a terminal."""
    if no_color or "NO_COLOR" in os.environ or os.environ.get("CLICOLOR") == "0":
        return False
    force = os.environ.get("CLICOLOR_FORCE")
    if force not in (None, "", "0"):
        return True
    return sys.stdout.isatty()

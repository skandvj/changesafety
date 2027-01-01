"""Classify manifest ignore requests. Analysis never honors them."""

from collections.abc import Iterable
from pathlib import PurePosixPath

from changesafety.git.adapter import TreeEntry

_DOC_SUFFIXES = frozenset({".md", ".rst", ".adoc", ".html"})
_DOC_NAMES = frozenset({"README", "LICENSE", "NOTICE", "AUTHORS", "CHANGELOG"})
_PROTECTED_DIRS = frozenset({"test", "tests", "fixtures", "testdata", "config", ".github"})


def ineligibility(path: str, entries: Iterable[TreeEntry], claimed: bool) -> str | None:
    """Why `path` could never be ignored, or None if it is a documentation candidate."""
    if claimed:
        return "claimed by a component, check input, shared input, or full-suite input"
    for e in entries:
        if not e.is_regular:
            return "not a regular file"
        if e.mode == "100755":
            return "executable file"
    p = PurePosixPath(path)
    if _PROTECTED_DIRS & {part.lower() for part in p.parts[:-1]}:
        return "inside a test, fixture, or configuration directory"
    if p.suffix.lower() in _DOC_SUFFIXES or p.name in _DOC_NAMES:
        return None
    return "not a recognized documentation file"

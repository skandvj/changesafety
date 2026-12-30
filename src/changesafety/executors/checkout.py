"""Materialize a commit's blobs into a fresh directory without `git checkout`."""

from collections.abc import Mapping
from pathlib import Path

from changesafety.errors import InputError
from changesafety.git.adapter import GitRepo, TreeEntry

MAX_CHECKOUT_BYTES = 200_000_000


def load_tree(repo: GitRepo, tree: Mapping[str, TreeEntry]) -> dict[str, bytes]:
    for e in tree.values():
        if not e.is_regular:
            raise InputError(f"cannot execute: {e.path!r} is a symlink or submodule")
    if sum(e.size for e in tree.values()) > MAX_CHECKOUT_BYTES:
        raise InputError("checkout exceeds the size limit")
    return repo.read_blobs(tree.values())


def materialize(tree: Mapping[str, TreeEntry], blobs: Mapping[str, bytes], dest: Path) -> None:
    for path, e in sorted(tree.items()):
        target = dest / path
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:  # exclusive: rejects case-insensitive collisions
                f.write(blobs[e.oid])
        except (FileExistsError, NotADirectoryError):
            raise InputError(f"path collision in checkout: {path!r}") from None
        target.chmod(0o755 if e.mode == "100755" else 0o644)

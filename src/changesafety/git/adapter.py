"""Read-only access to immutable Git objects.

Only the plumbing commands in ALLOWED_COMMANDS can run. The working tree and
index are never consulted unless the caller asks for a worktree snapshot.
"""

import os
import re
import shutil
import subprocess
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from changesafety.errors import InputError, ToolError
from changesafety.limits import DEFAULT_LIMITS, Limits

ALLOWED_COMMANDS = frozenset(
    {
        "config",
        "rev-parse",
        "cat-file",
        "merge-base",
        "ls-tree",
        "diff-tree",
        "rev-list",
        "ls-files",
        "hash-object",
        "update-index",
        "read-tree",
        "write-tree",
        "commit-tree",
    }
)
_WORKTREE_COMMANDS = frozenset(
    {"ls-files", "hash-object", "update-index", "read-tree", "write-tree", "commit-tree"}
)

_HARDENING = (
    "--no-pager",
    "--no-replace-objects",
    "--no-optional-locks",
    "--literal-pathspecs",
    "-c", "core.fsmonitor=false",
    "-c", f"core.hooksPath={os.devnull}",
    "-c", "core.untrackedCache=false",
    "-c", "protocol.allow=never",
    "-c", "diff.external=",
    "-c", "diff.ignoreSubmodules=none",
    "-c", "core.quotePath=false",
    "-c", "log.showSignature=false",
)  # fmt: skip

_OID = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# Characters with no place in a single revision name. ':' would allow path and
# message-search syntax; whitespace and control characters are never valid.
_BAD_REF = re.compile(r"[\s\x00-\x1f\x7f:\\]")

REGULAR_MODES = frozenset({"100644", "100755", "100664"})
SYMLINK_MODE = "120000"
GITLINK_MODE = "160000"


@dataclass(frozen=True)
class TreeEntry:
    path: str
    mode: str
    oid: str
    size: int  # 0 for gitlinks

    @property
    def is_regular(self) -> bool:
        return self.mode in REGULAR_MODES


@dataclass(frozen=True)
class RawChange:
    path: str
    status: str  # added | deleted | modified | type_changed


_STATUS = {"A": "added", "D": "deleted", "M": "modified", "T": "type_changed"}


def clean_env() -> dict[str, str]:
    """A fresh environment. Nothing from the caller's GIT_* variables survives."""
    return {
        "PATH": os.environ.get("PATH", os.defpath),
        "LC_ALL": "C",
        "HOME": os.devnull,
        "XDG_CONFIG_HOME": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": os.devnull,
        "GIT_ADVICE": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_PROTOCOL_FROM_USER": "0",
    }


def validate_ref(ref: str, limits: Limits = DEFAULT_LIMITS) -> str:
    if not ref:
        raise InputError("revision must not be empty")
    if len(ref) > limits.max_ref_length:
        raise InputError("revision is too long")
    if ref.startswith("-"):
        raise InputError(f"revision must not start with '-': {ref!r}")
    if _BAD_REF.search(ref):
        raise InputError(f"revision contains unsupported characters: {ref!r}")
    try:
        ref.encode("utf-8")
    except UnicodeEncodeError:
        raise InputError("revision is not valid UTF-8") from None
    return ref


def decode_path(raw: bytes, limits: Limits = DEFAULT_LIMITS) -> str:
    if len(raw) > limits.max_path_bytes:
        raise InputError("tracked path exceeds the length limit")
    try:
        path = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise InputError(f"tracked path is not valid UTF-8: {raw!r}") from None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in path):
        raise InputError(f"tracked path contains control characters: {path!r}")
    for part in path.split("/"):
        if part in ("", ".", "..") or part.lower() == ".git":
            raise InputError(f"unsupported tracked path: {path!r}")
    return path


def _locate_git_dir(repo: Path) -> Path:
    try:
        root = repo.resolve(strict=True)
    except (OSError, RuntimeError):
        raise InputError(f"repository path does not exist: {repo}") from None
    if not root.is_dir():
        raise InputError(f"repository path is not a directory: {repo}")
    dotgit = root / ".git"
    if dotgit.exists():
        return dotgit  # directory, or a gitfile for linked worktrees
    if (root / "HEAD").is_file() and (root / "objects").is_dir():
        return root  # bare repository
    raise InputError(f"not the root of a Git repository: {repo}")


class GitRepo:
    def __init__(self, repo: Path, limits: Limits = DEFAULT_LIMITS) -> None:
        self.limits = limits
        self.git_dir = _locate_git_dir(repo)
        # Ignore relative PATH entries so a `git` in the current directory is never used.
        safe_path = os.pathsep.join(
            p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if os.path.isabs(p)
        )
        exe = shutil.which("git", path=safe_path) if safe_path else None
        if exe is None:
            raise ToolError("git executable not found on PATH")
        self._exe = os.path.abspath(exe)
        code, out, _ = self._run("rev-parse", "--git-dir")
        if code != 0 or not out:
            raise InputError(f"cannot open Git repository: {repo}")
        _, promisor, _ = self._run(
            "config", "--get-regexp", r"^(extensions\.partialclone|remote\..*\.promisor)$"
        )
        if promisor.strip():
            raise InputError("partial clones are not supported; use a full clone")

    # -- process handling -------------------------------------------------

    def work_tree(self) -> Path:
        parent = self.git_dir.parent
        if self.git_dir.name == ".git" or (parent / ".git").exists():
            return parent.resolve()
        raise InputError("--worktree needs a repository with a working tree")

    def _run(
        self,
        command: str,
        *args: str,
        stdin: bytes = b"",
        extra_env: dict[str, str] | None = None,
    ) -> tuple[int, bytes, bytes]:
        if command not in ALLOWED_COMMANDS:
            raise ToolError(f"git command not allowed: {command}")
        argv = [self._exe, *_HARDENING, f"--git-dir={self.git_dir}"]
        if command in _WORKTREE_COMMANDS:
            argv.append(f"--work-tree={self.work_tree()}")
        argv.extend((command, *args))
        env = clean_env()
        if extra_env:
            env.update(extra_env)
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                cwd=self.git_dir.parent,
                shell=False,
            )
        except OSError as exc:
            raise ToolError(f"cannot start git: {exc}") from exc
        stdin_pipe, stdout_pipe, stderr_pipe = proc.stdin, proc.stdout, proc.stderr
        if stdin_pipe is None or stdout_pipe is None or stderr_pipe is None:
            raise ToolError("cannot open git pipes")
        timed_out = threading.Event()

        def kill() -> None:
            timed_out.set()
            proc.kill()

        def feed() -> None:
            try:
                stdin_pipe.write(stdin)
                stdin_pipe.close()
            except (BrokenPipeError, ValueError):
                pass

        err = bytearray()

        def drain() -> None:
            while chunk := stderr_pipe.read(65536):
                if len(err) < 65536:
                    err.extend(chunk)

        timer = threading.Timer(self.limits.git_timeout_seconds, kill)
        threads = [threading.Thread(target=feed), threading.Thread(target=drain)]
        out = bytearray()
        overflow = False
        timer.start()
        for t in threads:
            t.start()
        try:
            while chunk := stdout_pipe.read(1 << 16):
                out.extend(chunk)
                if len(out) > self.limits.max_git_output_bytes:
                    overflow = True
                    proc.kill()
                    break
        finally:
            if proc.poll() is None:
                proc.kill()
            code = proc.wait()
            timer.cancel()
            for t in threads:
                t.join()
            stdout_pipe.close()
            stderr_pipe.close()
        if overflow:
            raise InputError(f"git {command} output exceeds the size limit")
        if timed_out.is_set():
            raise ToolError(f"git {command} timed out")
        return code, bytes(out), bytes(err)

    def _ok(
        self,
        command: str,
        *args: str,
        stdin: bytes = b"",
        extra_env: dict[str, str] | None = None,
    ) -> bytes:
        code, out, err = self._run(command, *args, stdin=stdin, extra_env=extra_env)
        if code != 0:
            detail = err.decode("utf-8", "replace").strip()[:500]
            raise ToolError(f"git {command} failed ({code}): {detail}")
        return out

    @staticmethod
    def _oid(raw: bytes) -> str:
        oid = raw.decode("ascii", "replace").strip()
        if not _OID.fullmatch(oid):
            raise ToolError(f"git returned an unexpected object id: {oid[:80]!r}")
        return oid

    # -- queries ----------------------------------------------------------

    def resolve_commit(self, ref: str) -> str:
        validate_ref(ref, self.limits)
        code, out, _ = self._run(
            "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"
        )
        if code != 0:
            hint = ""
            if ref in {"HEAD~1", "HEAD^", "@~1"}:
                hint = ("; if this repository has only one commit, pass --base with the "
                        "commit to compare against")  # fmt: skip
            raise InputError(f"cannot resolve revision to a commit: {ref!r}{hint}")
        oid = self._oid(out)
        if self._ok("cat-file", "-t", oid).strip() != b"commit":
            raise InputError(f"revision is not a commit: {ref!r}")
        return oid

    def merge_base(self, a: str, b: str) -> str:
        code, out, err = self._run("merge-base", "--all", a, b)
        bases = [self._oid(line) for line in out.split()]
        if code == 1 and not bases:
            raise InputError("no merge base: the revisions have no common history")
        if code != 0:
            raise ToolError(f"git merge-base failed: {err.decode('utf-8', 'replace')[:500]}")
        if len(bases) != 1:
            raise InputError(f"expected exactly one merge base, found {len(bases)}")
        return bases[0]

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        code, _, err = self._run("merge-base", "--is-ancestor", ancestor, descendant)
        if code not in (0, 1):
            raise ToolError(f"git merge-base failed: {err.decode('utf-8', 'replace')[:500]}")
        return code == 0

    def root_commits(self, commit: str) -> tuple[str, ...]:
        out = self._ok("rev-list", "--max-parents=0", commit, "--")
        return tuple(sorted(self._oid(line) for line in out.split()))

    def is_shallow(self) -> bool:
        return self._ok("rev-parse", "--is-shallow-repository").strip() == b"true"

    def list_tree(self, commit: str) -> dict[str, TreeEntry]:
        out = self._ok("ls-tree", "-r", "-z", "-l", "--full-tree", commit)
        records = out.split(b"\0")
        if records and records[-1] == b"":
            records.pop()
        if len(records) > self.limits.max_tree_entries:
            raise InputError("repository tree exceeds the entry limit")
        entries: dict[str, TreeEntry] = {}
        for record in records:
            meta, sep, raw_path = record.partition(b"\t")
            fields = meta.split()
            if not sep or len(fields) != 4:
                raise ToolError("unexpected git ls-tree output")
            mode, _kind, oid, size = fields
            path = decode_path(raw_path, self.limits)
            if path in entries:
                raise InputError(f"duplicate tracked path: {path!r}")
            if size != b"-" and not size.isdigit():
                raise ToolError(f"object for {path!r} is missing or unreadable")
            entries[path] = TreeEntry(
                path, mode.decode("ascii"), self._oid(oid), 0 if size == b"-" else int(size)
            )
        return entries

    def diff(self, base: str, head: str) -> list[RawChange]:
        out = self._ok(
            "diff-tree", "-r", "-z", "--raw", "--no-commit-id", "--no-abbrev",
            "--no-renames", "--no-ext-diff", "--no-textconv",
            "--ignore-submodules=none", base, head, "--",
        )  # fmt: skip
        fields = out.split(b"\0")
        if fields and fields[-1] == b"":
            fields.pop()
        if len(fields) % 2:
            raise ToolError("unexpected git diff-tree output")
        changes = []
        for meta, raw_path in zip(fields[::2], fields[1::2], strict=True):
            status = _STATUS.get(meta.split()[-1].decode("ascii"))
            if status is None:
                raise ToolError(f"unexpected diff status in {meta!r}")
            changes.append(RawChange(decode_path(raw_path, self.limits), status))
        return sorted(changes, key=lambda c: c.path)

    def read_blobs(self, entries: Iterable[TreeEntry]) -> dict[str, bytes]:
        """Read regular blobs by object id. Callers check sizes beforehand."""
        wanted: dict[str, int] = {}
        for e in entries:
            if not e.is_regular:
                raise ToolError(f"refusing to read non-regular entry {e.path!r}")
            wanted[e.oid] = e.size
        if not wanted:
            return {}
        oids: Sequence[str] = sorted(wanted)
        out = self._ok("cat-file", "--batch", stdin="".join(f"{o}\n" for o in oids).encode())
        blobs: dict[str, bytes] = {}
        pos = 0
        for oid in oids:
            end = out.find(b"\n", pos)
            header = out[pos:end].split() if end >= 0 else []
            if header != [oid.encode(), b"blob", str(wanted[oid]).encode()]:
                raise ToolError(f"cannot read blob {oid}")
            start = end + 1
            blobs[oid] = out[start : start + wanted[oid]]
            pos = start + wanted[oid] + 1
        return blobs

    def snapshot_worktree(self, parent: str) -> str:
        """Write a dangling commit for the current worktree. HEAD is not moved."""
        parent = self.resolve_commit(parent)
        root = self.work_tree()
        index = self.git_dir / f"changesafety-index-{os.getpid()}"
        env = {
            "GIT_INDEX_FILE": str(index),
            "GIT_AUTHOR_NAME": "ChangeSafety",
            "GIT_AUTHOR_EMAIL": "changesafety@invalid",
            "GIT_COMMITTER_NAME": "ChangeSafety",
            "GIT_COMMITTER_EMAIL": "changesafety@invalid",
            "GIT_AUTHOR_DATE": "1970-01-01T00:00:00 +0000",
            "GIT_COMMITTER_DATE": "1970-01-01T00:00:00 +0000",
        }
        try:
            if index.exists():
                index.unlink()
            self._ok("read-tree", parent, extra_env=env)
            tracked = _nul_paths(self._ok("ls-files", "-z", "-c", extra_env=env), self.limits)
            untracked = _nul_paths(
                self._ok("ls-files", "-z", "-o", "--exclude-standard", extra_env=env),
                self.limits,
            )
            wanted = sorted(set(tracked) | set(untracked))
            if len(wanted) > self.limits.max_tree_entries:
                raise InputError("worktree exceeds the entry limit")
            total = 0
            removed: list[str] = []
            added: list[bytes] = []
            for path in wanted:
                target = root / path
                if target.is_symlink() or not target.is_file():
                    if path in tracked and not target.exists():
                        removed.append(path)
                        continue
                    raise InputError(f"cannot snapshot {path!r}: not a regular file")
                data = target.read_bytes()
                total += len(data)
                if total > self.limits.max_total_source_bytes:
                    raise InputError("worktree sources exceed the total size limit")
                oid = self._oid(
                    self._ok("hash-object", "-w", "--no-filters", "--stdin", stdin=data)
                )
                mode = "100755" if os.access(target, os.X_OK) else "100644"
                added.append(f"{mode} {oid} 0\t{path}".encode() + b"\0")
            if removed:
                self._ok(
                    "update-index",
                    "--force-remove",
                    "-z",
                    "--stdin",
                    stdin=b"".join(p.encode() + b"\0" for p in removed),
                    extra_env=env,
                )
            if added:
                self._ok(
                    "update-index",
                    "--add",
                    "-z",
                    "--index-info",
                    stdin=b"".join(added),
                    extra_env=env,
                )
            tree = self._oid(self._ok("write-tree", extra_env=env))
            commit = self._oid(
                self._ok(
                    "commit-tree",
                    tree,
                    "-p",
                    parent,
                    "-m",
                    "changesafety worktree snapshot",
                    extra_env=env,
                )
            )
            return commit
        finally:
            if index.exists():
                index.unlink()


def _nul_paths(raw: bytes, limits: Limits) -> list[str]:
    records = raw.split(b"\0")
    if records and records[-1] == b"":
        records.pop()
    return [decode_path(item, limits) for item in records]

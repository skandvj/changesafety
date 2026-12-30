import os
import stat
from dataclasses import replace

import pytest

from changesafety.errors import ConfigError, InputError, ToolError
from changesafety.git.adapter import GitRepo, decode_path
from changesafety.limits import DEFAULT_LIMITS
from tests.helpers import Repo, dump, gap_kinds, manifest, modules


@pytest.fixture
def small(repo):
    repo.files = {"changesafety.yaml": dump(manifest()), "src/a.py": "import b\n", "src/b.py": ""}
    return repo


def test_a8_side_effects_never_run(small, tmp_path):
    marker = tmp_path / "ran"
    small.write("src/b.py", f"open({str(marker)!r}, 'w').write('x')\nraise SystemExit(9)\n")
    base = small.commit()
    small.append("src/b.py")
    small.analyze(base, small.commit(base))
    assert not marker.exists()


def test_repo_configured_programs_never_run(small, tmp_path):
    marker = tmp_path / "pwned"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    small.write(".gitattributes", "* diff=evil filter=evil\n")
    base = small.commit()
    small.append("src/b.py")
    head = small.commit(base)
    small.git("checkout", "-q", "--detach", head)
    for key in (
        "core.fsmonitor",
        "diff.external",
        "diff.evil.textconv",
        "diff.evil.command",
        "filter.evil.clean",
        "filter.evil.smudge",
        "core.pager",
        "gpg.program",
    ):
        small.git("config", key, str(script))
    hooks = small.path / ".git" / "hooks"
    for hook in ("post-index-change", "reference-transaction", "post-checkout"):
        (hooks / hook).write_text(script.read_text())
        (hooks / hook).chmod(0o755)
    (small.path / "src/b.py").write_text("dirty\n")
    assert modules(small.analyze(base, head)) == {"src/a.py", "src/b.py"}
    assert not marker.exists()


def test_inherited_git_env_ignored(small, monkeypatch, tmp_path):
    c = small.commit()
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.bare=maybe'")
    assert small.analyze(c, c)["comparison"]["head"]["commit"] == c


def test_replace_refs_ignored(small):
    base = small.commit()
    small.append("src/b.py")
    head = small.commit(base)
    small.git("replace", head, base)
    assert modules(small.analyze(base, head)) == {"src/a.py", "src/b.py"}


def test_disallowed_command(small):
    with pytest.raises(ToolError):
        GitRepo(small.path)._run("status")


def test_non_commit_and_bad_repos(small, tmp_path):
    small.commit()
    git = GitRepo(small.path)
    with pytest.raises(InputError):
        git.resolve_commit(small.blob("hello"))
    (small.path / "sub").mkdir()
    for bad in (tmp_path / "missing", small.path / "sub", small.path / ".git" / "HEAD"):
        with pytest.raises(InputError):
            GitRepo(bad)


def test_partial_clone_rejected(small):
    small.git("config", "remote.origin.promisor", "true")
    with pytest.raises(InputError, match="partial"):
        GitRepo(small.path)


def test_bare_and_sha256(small, tmp_path):
    c = small.commit()
    small.git("update-ref", "refs/heads/main", c)
    small.git("clone", "-q", "--bare", str(small.path), str(tmp_path / "bare.git"))
    assert GitRepo(tmp_path / "bare.git").resolve_commit("main") == c
    other = Repo(tmp_path / "r256", "sha256")
    other.files = dict(small.files)
    d = other.commit()
    assert len(other.analyze(d, d)["comparison"]["base"]["commit"]) == 64


@pytest.mark.parametrize("raw", [b"\xff.py", b"../x", b"a//b", b"/abs", b"a\nb", b".git/config"])
def test_bad_paths(raw):
    with pytest.raises(InputError):
        decode_path(raw)


def test_non_utf8_path_in_tree(small):
    tree = small.git("mktree", "-z", stdin=b"100644 blob " + small.blob("x").encode() + b"\t\xff\0")
    c = small.commit_tree(tree)
    with pytest.raises(InputError, match="UTF-8"):
        small.analyze(c, c)


def test_limits(small):
    c = small.commit()
    for field in ("max_tree_entries", "max_total_source_bytes", "max_git_output_bytes"):
        with pytest.raises(InputError):
            small.analyze(c, c, limits=replace(DEFAULT_LIMITS, **{field: 2}))


def test_missing_git(small, monkeypatch):
    monkeypatch.setenv("PATH", os.devnull)
    with pytest.raises(ToolError):
        GitRepo(small.path)


def test_manifest_must_be_regular_and_present(small):
    c = small.commit()
    with pytest.raises(ConfigError, match="not found"):
        small.analyze(c, c, manifest_path="other.yaml")
    small.remove("changesafety.yaml")
    d = small.commit(extra={"changesafety.yaml": ("120000", small.blob("/etc/passwd"))})
    with pytest.raises(ConfigError, match="regular"):
        small.analyze(d, d)


def test_symlinked_root(small):
    small.files = {"changesafety.yaml": dump(manifest())}
    c = small.commit(extra={"src": ("120000", small.blob("/etc"))})
    assert gap_kinds(small.analyze(c, c)) == {"symlink"}


def test_grafts_ignored(small):
    base = small.commit()
    small.append("src/b.py")
    head = small.commit(base)
    (small.path / ".git" / "info").mkdir(exist_ok=True)
    (small.path / ".git" / "info" / "grafts").write_text(head + "\n")
    assert GitRepo(small.path).merge_base(base, head) == base


def test_relative_path_entry_ignored(small, tmp_path, monkeypatch):
    fake = tmp_path / "git"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", ".:" + os.environ["PATH"])
    GitRepo(small.path)

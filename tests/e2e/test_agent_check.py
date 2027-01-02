"""Agent-readable check output and the local worktree snapshot."""

import json
import os
import stat

from changesafety.cli.main import NOTICE, WORKTREE_NOTICE, main
from changesafety.git.adapter import GitRepo


def _approval(repo, tmp_path, capsys, base, head, worktree=False):
    argv = ["approval-template", "--repo", str(repo.path), "--base", base, "--head", head]
    if worktree:
        argv.append("--worktree")
    assert main(argv) == 0
    path = tmp_path / "approval.yaml"
    path.write_text(capsys.readouterr().out)
    return path


def test_check_json_tells_an_agent_what_to_do_next(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    approval = _approval(greenhouse, tmp_path, capsys, base, head)
    code = main([
        "check", "--repo", str(greenhouse.path), "--base", base, "--head", head,
        "--approval", str(approval), "--state-dir", str(tmp_path / "state"), "--json",
    ])  # fmt: skip
    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert code == 0
    assert captured.err.startswith(NOTICE)
    assert doc["verdict"] == "PASS"
    assert doc["source"] == "commit"
    assert doc["next"] == "No further ChangeSafety action is required for this commit."
    assert doc["reasons"] == []
    assert "selected_tests" in doc


def test_default_check_still_ignores_uncommitted_files(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    greenhouse.git("checkout", "-q", "--detach", head)
    (greenhouse.path / "src/greenhouse/soil.py").write_text("DIRTY = 1\n")
    assert main([
        "analyze", "--repo", str(greenhouse.path), "--base", base, "--head", head, "--json",
    ]) == 0  # fmt: skip
    clean = json.loads(capsys.readouterr().out)
    assert "src/greenhouse/soil.py" in [f["path"] for f in clean["changed_files"]]
    dirty_analyze = main([
        "analyze", "--repo", str(greenhouse.path), "--base", base, "--head", head, "--json",
    ])  # fmt: skip
    again = json.loads(capsys.readouterr().out)
    assert dirty_analyze == 0
    assert again["changed_files"] == clean["changed_files"]
    assert again["comparison"]["source"] == "commit"


def test_worktree_check_sees_uncommitted_edits(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    greenhouse.git("checkout", "-q", "--detach", head)
    target = greenhouse.path / "src/greenhouse/soil.py"
    target.write_text(target.read_text() + "\nWORKTREE = 1\n")
    approval = _approval(greenhouse, tmp_path, capsys, base, head, worktree=True)
    code = main([
        "check", "--repo", str(greenhouse.path), "--base", base, "--head", head,
        "--approval", str(approval), "--state-dir", str(tmp_path / "state"),
        "--worktree", "--json",
    ])  # fmt: skip
    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert captured.err.startswith(WORKTREE_NOTICE)
    assert doc["source"] == "worktree"
    assert doc["report"]["comparison"]["worktree_parent"] == head
    assert doc["head"] != head
    assert GitRepo(greenhouse.path).resolve_commit("HEAD") == head
    assert code in (0, 1, 2)
    if doc["verdict"] == "PASS":
        assert doc["next"] == "Commit the change, then run check on the commit before merge."
    if doc.get("selection"):
        assert doc["selection"].get("recorded") is False


def test_worktree_snapshot_does_not_run_clean_filters(greenhouse, tmp_path):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    greenhouse.git("checkout", "-q", "--detach", head)
    marker = tmp_path / "filtered"
    script = tmp_path / "evil.sh"
    script.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    greenhouse.git("config", "filter.evil.clean", str(script))
    (greenhouse.path / ".gitattributes").write_text("* filter=evil\n")
    (greenhouse.path / "src/greenhouse/soil.py").write_text("WORKTREE = 1\n")
    snap = GitRepo(greenhouse.path).snapshot_worktree(head)
    assert snap != head
    assert not marker.exists()
    assert GitRepo(greenhouse.path).resolve_commit("HEAD") == head
    os.environ.pop("GIT_INDEX_FILE", None)

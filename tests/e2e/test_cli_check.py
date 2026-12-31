"""The everyday check command."""

import json

import pytest

from changesafety.cli.main import main


def _approval(repo, tmp_path, capsys, base, head):
    assert (
        main(["approval-template", "--repo", str(repo.path), "--base", base, "--head", head]) == 0
    )
    path = tmp_path / "approval.yaml"
    path.write_text(capsys.readouterr().out)
    return path


def test_check_runs_the_greenhouse_change(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    approval = _approval(greenhouse, tmp_path, capsys, base, head)
    code = main([
        "check", "--repo", str(greenhouse.path), "--base", base, "--head", head,
        "--approval", str(approval), "--state-dir", str(tmp_path / "state"), "--no-color",
    ])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert "PASS" in out
    assert "src/greenhouse/soil.py" in out
    assert "soil" in out
    assert "Shadow:" in out


def test_check_defaults_to_the_latest_commit(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    greenhouse.git("update-ref", "refs/heads/main", head)
    approval = _approval(greenhouse, tmp_path, capsys, base, head)
    code = main([
        "check", "--repo", str(greenhouse.path), "--approval", str(approval),
        "--state-dir", str(tmp_path / "state"), "--format", "json",
    ])  # fmt: skip
    doc = json.loads(capsys.readouterr().out)
    assert code == 0
    assert doc["command"] == "check"
    assert doc["verdict"] == "PASS"
    assert doc["changed_files"] == ["src/greenhouse/soil.py"]


def test_check_json_keeps_the_full_records(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    approval = _approval(greenhouse, tmp_path, capsys, base, head)
    assert main([
        "check", "--repo", str(greenhouse.path), "--base", base, "--head", head,
        "--approval", str(approval), "--state-dir", str(tmp_path / "state"), "--format", "json",
    ]) == 0  # fmt: skip
    doc = json.loads(capsys.readouterr().out)
    assert doc["plan"]["plan_id"] == doc["plan_id"]
    assert doc["run"]["run_id"] == doc["run_id"]
    assert doc["report"]["changed_files"][0]["path"] == "src/greenhouse/soil.py"


def test_check_refuses_a_mismatched_trust_head(greenhouse, tmp_path, capsys):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    approval = _approval(greenhouse, tmp_path, capsys, base, head)
    code = main([
        "check", "--repo", str(greenhouse.path), "--base", base, "--head", head,
        "--approval", str(approval), "--state-dir", str(tmp_path / "state"),
        "--trust-head", base, "--no-color",
    ])  # fmt: skip
    out = capsys.readouterr().out
    assert code == 2
    assert "INCONCLUSIVE" in out
    assert "REFUSED" in out


def test_help_shows_the_everyday_command(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["--help"])
    assert caught.value.code == 0
    out = capsys.readouterr().out
    assert "Everyday commands:" in out
    assert "Durable mode:" in out
    assert "changesafety check --approval ../approval.yaml" in out
    assert "Exit codes:" in out


def test_check_help_describes_flags_and_examples(capsys):
    with pytest.raises(SystemExit) as caught:
        main(["check", "--help"])
    assert caught.value.code == 0
    out = capsys.readouterr().out
    assert "everyday command" in out
    assert "approval file outside the repository" in out
    assert "repository root (default: .)" in out
    assert "changesafety check --approval ../approval.yaml --json" in out


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "Everyday commands:" in capsys.readouterr().out


def test_help_command_shows_check_help(capsys):
    assert main(["help", "check"]) == 0
    assert "everyday command" in capsys.readouterr().out


def test_check_without_approval_explains_the_first_step(greenhouse, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("CHANGESAFETY_APPROVAL", raising=False)
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    greenhouse.git("update-ref", "refs/heads/main", head)
    code = main([
        "check", "--repo", str(greenhouse.path), "--state-dir", str(tmp_path / "state"),
    ])  # fmt: skip
    err = capsys.readouterr().err
    assert code == 4
    assert "missing approval file" in err
    assert "approval-template" in err


def test_check_reads_the_approval_from_the_environment(greenhouse, tmp_path, capsys, monkeypatch):
    base = greenhouse.commit()
    greenhouse.append("src/greenhouse/soil.py")
    head = greenhouse.commit(base)
    greenhouse.git("update-ref", "refs/heads/main", head)
    approval = _approval(greenhouse, tmp_path, capsys, base, head)
    monkeypatch.setenv("CHANGESAFETY_APPROVAL", str(approval))
    code = main([
        "check", "--repo", str(greenhouse.path), "--state-dir", str(tmp_path / "state"), "--json",
    ])  # fmt: skip
    doc = json.loads(capsys.readouterr().out)
    assert code == 0
    assert doc["verdict"] == "PASS"


def test_no_color_environment_disables_color(monkeypatch):
    from changesafety.cli.options import want_color

    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("CLICOLOR", raising=False)
    monkeypatch.delenv("CLICOLOR_FORCE", raising=False)
    assert want_color() is True
    monkeypatch.setenv("NO_COLOR", "1")
    assert want_color() is False
    assert want_color(no_color=True) is False

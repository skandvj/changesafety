import pytest

from scripts.audit_deps import LOCK, audit, pins


def test_lock_file_is_fully_pinned():
    assert "pytest" in dict(pins(LOCK.read_text()))


@pytest.mark.parametrize("text", ["", "# nothing\n", "requests>=2\n", "-e .\n"])
def test_unpinned_input_is_not_clean(text):
    assert audit(text, lambda *_: {"vulnerabilities": []}) == 2


def test_outcomes(capsys):
    vuln = {"id": "PYSEC-1", "fixed_in": ["2.0"], "withdrawn": None}
    assert audit("a==1", lambda *_: {"vulnerabilities": []}) == 0
    assert audit("a==1", lambda *_: {"vulnerabilities": [vuln]}) == 1
    assert "a==1: PYSEC-1 (fixed in 2.0)" in capsys.readouterr().out
    gone = {**vuln, "withdrawn": "2026-01-01"}
    assert audit("a==1", lambda *_: {"vulnerabilities": [gone]}) == 0


def test_failed_lookup_is_not_clean():
    def down(*_):
        raise OSError("offline")

    assert audit("a==1", down) == 2
    assert audit("a==1", lambda *_: {}) == 2
    assert audit("a==1", lambda *_: {"vulnerabilities": None}) == 2

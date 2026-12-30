from ferry.audit import record


def test_record():
    assert record("x") == "audit:x"

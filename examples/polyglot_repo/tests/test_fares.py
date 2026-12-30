from ferry.fares import fare


def test_fare():
    assert fare(2) == 6

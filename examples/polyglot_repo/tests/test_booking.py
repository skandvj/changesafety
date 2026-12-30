from ferry.booking import book


def test_book():
    assert book(1) == {"price": 3}

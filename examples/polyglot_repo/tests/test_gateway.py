from ferry.gateway import route


def test_route():
    assert route().startswith("/v1")

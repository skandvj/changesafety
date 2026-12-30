from greenhouse.irrigation import litres


def test_flow():
    assert litres(10, 20) == 2

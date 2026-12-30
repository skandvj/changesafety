from greenhouse import moisture, waterlog


def test_modules_load():
    assert callable(moisture.read) and callable(waterlog.record)

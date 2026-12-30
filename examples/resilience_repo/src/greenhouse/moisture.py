from greenhouse.kv import Unavailable, command


def read():
    try:
        cached = command("cache", "GET", "moisture")
        if cached is not None:
            return {"moisture": int(cached), "source": "cache"}
    except Unavailable:
        pass  # fall back to the store
    value = command("store", "GET", "moisture")
    try:
        command("cache", "SET", "moisture", value)
    except Unavailable:
        pass
    return {"moisture": int(value), "source": "store"}

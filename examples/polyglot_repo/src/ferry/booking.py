from ferry.fares import fare


def book(zones):
    return {"price": fare(zones)}

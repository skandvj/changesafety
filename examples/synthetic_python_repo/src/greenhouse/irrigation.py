from . import schedule


def litres(pct, temp_c):
    return 2 if schedule.should_water(pct, temp_c) else 0

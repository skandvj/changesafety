from greenhouse.soil import moisture_ok
from greenhouse.units import c_to_f


def should_water(pct, temp_c):
    return not moisture_ok(pct) or c_to_f(temp_c) > 90

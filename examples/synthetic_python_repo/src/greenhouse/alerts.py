from greenhouse import thresholds


def alert(temp_c):
    return temp_c > thresholds.MAX_C

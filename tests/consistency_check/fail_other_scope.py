# `total` is bound only inside `load`, so `report` cannot see it.
def load():
    total = 3
    return total


def report():
    return total

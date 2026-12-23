# Valid code the checker used to reject: one function name with two different signatures, and a
# decorator that changes what a call needs. Calls to these are left out of the argument-count check.
def run(a):
    return a


def other():
    def run(a, b):
        return a + b
    return run(1, 2)


def deco(fn):
    return lambda: fn(1)


@deco
def wrapped(a):
    return a


class Runner:
    def go(self):
        return 1


def go(a, b):
    return a + b


print(run(1), other(), wrapped(), Runner().go(), go(1, 2))

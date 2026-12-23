# Valid code the checker used to reject: positional-only parameters (before `/`) count as
# positional when calls are matched against the definition.
def pair(first, /, second):
    return first, second


def triple(a, b, /, c=0):
    return a, b, c


print(pair(1, 2), pair(1, second=2), triple(1, 2), triple(1, 2, 3))

# Valid uses of names across scopes.
from typing import List

LIMIT = 3
squares = [(last := n * n) for n in range(LIMIT)]
print(last, squares)


class Config:
    size = 1
    Items = List[int]
    doubled = [value * 2 for value in range(LIMIT)]

    def get(self, count: Items = size) -> Items:
        return count


def set_flag():
    global flag
    flag = True


def read_flag():
    return flag


def outer():
    count = 0

    def inner(step: int = LIMIT) -> int:
        nonlocal count
        count += step
        return count

    return inner, lambda: count

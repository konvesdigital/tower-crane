import sys


class Box:
    def __init__(self):
        self._size = 0

    @property
    def size(self):
        return self._size

    @size.setter
    def size(self, value):
        self._size = value

    def load(self):
        return 1


def load():
    return 2


if sys.platform == "win32":
    def pick():
        return "win"
else:
    def pick():
        return "other"


table = {"a": 1, "b": 2}
other = {1: "x", True: "y", "1": "z"}
print(Box().size, load(), pick(), table, other)

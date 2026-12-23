# Valid code the checker used to reject: names bound by `:=`, `async with ... as`, and the
# implicit `__class__` inside a method.
import asyncio


def walrus(items):
    if (count := len(items)) > 2:
        return count
    return 0


async def async_with(conn):
    async with conn as handle:
        return handle


class Thing:
    def which(self):
        return __class__


print(walrus([1, 2, 3]), asyncio, Thing().which())

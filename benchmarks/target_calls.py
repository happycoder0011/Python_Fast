"""Targeted workload: heavy small-function call and frame overhead."""

DEFAULT_N = 150000


def leaf_a(x, y):
    return (x + y) ^ (x >> 1)


def leaf_b(x, y):
    return leaf_a(x + 1, y - 1) + 1


def mid(x, y):
    return leaf_b(x, y) + leaf_a(y, x)


def prepare(n):
    return n


def run(n):
    acc = 0
    for i in range(n):
        acc = (acc + mid(i & 255, (i * 3) & 255)) & 0xFFFFFFFF
    return acc


def verify(result, n):
    assert isinstance(result, int) and result >= 0

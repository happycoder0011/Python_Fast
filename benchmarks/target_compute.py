"""Targeted workload: tight pure-Python numeric computation loop."""

DEFAULT_N = 1400000


def prepare(n):
    return n


def run(n):
    acc = 0.0
    x = 1.000001
    for i in range(1, n + 1):
        acc += (x * i - 0.5) / (i + 1.0)
        x = 1.0 + (acc - int(acc)) * 0.01
    return round(acc, 6)


def verify(result, n):
    assert isinstance(result, float) and result > 0

"""Targeted workload: polymorphic attribute lookup and dynamic method dispatch."""

DEFAULT_N = 120000


class A:
    def __init__(self, v):
        self.v = v

    def compute(self, x):
        return self.v + x


class B:
    def __init__(self, v):
        self.v = v

    def compute(self, x):
        return self.v * 2 - x


class C:
    def __init__(self, v):
        self.v = v

    def compute(self, x):
        return (self.v ^ x) + 3


class D:
    def __init__(self, v):
        self.v = v

    def compute(self, x):
        return (self.v + x) >> 1


def prepare(n):
    objs = [A(1), B(2), C(3), D(4), A(5), B(6), C(7), D(8)]
    return (n, objs)


def run(state):
    n, objs = state
    acc = 0
    m = len(objs)
    for i in range(n):
        obj = objs[i % m]
        acc = (acc + obj.compute(i & 63) + obj.v) & 0xFFFFFFFF
    return acc


def verify(result, n):
    assert isinstance(result, int) and result >= 0

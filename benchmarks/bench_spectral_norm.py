"""General benchmark (pyperformance-style): spectral norm."""
import math

DEFAULT_N = 200


def eval_a(i, j):
    return 1.0 / ((i + j) * (i + j + 1) // 2 + i + 1)


def part_a_times_u(u):
    n = len(u)
    out = [0.0] * n
    for i in range(n):
        s = 0.0
        for j in range(n):
            s += eval_a(i, j) * u[j]
        out[i] = s
    return out


def part_at_times_u(u):
    n = len(u)
    out = [0.0] * n
    for i in range(n):
        s = 0.0
        for j in range(n):
            s += eval_a(j, i) * u[j]
        out[i] = s
    return out


def prepare(n):
    return n


def run(n):
    u = [1.0] * n
    v = [0.0] * n
    for _ in range(10):
        v = part_at_times_u(part_a_times_u(u))
        u = part_at_times_u(part_a_times_u(v))
    vbv = vv = 0.0
    for ue, ve in zip(u, v):
        vbv += ue * ve
        vv += ve * ve
    return round(math.sqrt(vbv / vv), 9)


def verify(result, n):
    assert isinstance(result, float) and 1.27 < result < 1.28, f"unexpected spectral norm: {result}"

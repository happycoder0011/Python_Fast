"""Targeted workload: heavy short-lived object, dict, and list allocations."""

DEFAULT_N = 400000


class Record:
    def __init__(self, idx, name):
        self.idx = idx
        self.name = name
        self.payload = {"a": idx, "b": idx + 1, "items": [idx, idx + 2, idx + 4]}


def prepare(n):
    return n


def run(n):
    total = 0
    for i in range(n):
        rec = Record(i, "item")
        tmp = [rec.payload["a"], rec.payload["b"], rec.payload["items"][2]]
        total += tmp[0] + tmp[2]
    return total


def verify(result, n):
    expected = sum(i + (i + 4) for i in range(n))
    assert result == expected, f"expected {expected}, got {result}"

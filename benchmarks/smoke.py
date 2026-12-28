"""Minimal smoke workload. This checks the harness; it is not a research benchmark."""

DEFAULT_N = 20000


class Item:
    pass


def prepare(n):
    """Create any input data before measurement starts."""
    return n


def run(n):
    """Run the measured workload and return a JSON-serializable checksum."""
    total = 0
    for i in range(n):
        item = Item()
        item.data = {"name": "alice", "age": 25, "scores": [1, 2, 3, 4, 5]}
        total += item.data["age"] + item.data["scores"][i % 5]
    return total


def verify(result, n):
    """Raise AssertionError if the result is incorrect."""
    expected = sum(25 + (i % 5) + 1 for i in range(n))
    assert result == expected, f"expected {expected}, got {result}"

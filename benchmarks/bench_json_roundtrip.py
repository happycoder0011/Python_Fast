"""General benchmark (pyperformance-style): JSON serialization and parsing."""
import json

DEFAULT_N = 450


def prepare(n):
    records = [
        {
            "id": i,
            "user": f"user_{i % 37}",
            "active": (i % 3) != 0,
            "score": round((i * 1.6180339) % 100.0, 4),
            "tags": ["alpha", "beta", f"g{i % 7}"],
            "meta": {"region": "us-west", "tier": i % 4, "retries": [0, 1, i % 5]},
        }
        for i in range(120)
    ]
    return (n, records)


def run(state):
    n, records = state
    total = 0
    for _ in range(n):
        raw = json.dumps(records)
        parsed = json.loads(raw)
        total += len(parsed) + parsed[-1]["id"]
    return total


def verify(result, n):
    expected = n * (120 + 119)
    assert result == expected, f"expected {expected}, got {result}"

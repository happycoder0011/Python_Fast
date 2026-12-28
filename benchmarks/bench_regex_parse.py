"""General benchmark (pyperformance-style): regex log parsing and aggregation."""
import re

DEFAULT_N = 1600
PATTERN = re.compile(
    r'^(?P<ip>\d+\.\d+\.\d+\.\d+) - (?P<user>\w+) \[(?P<ts>[^\]]+)\] '
    r'"(?P<method>GET|POST|PUT) (?P<path>/\S+) HTTP/1\.1" (?P<status>\d{3}) (?P<size>\d+)$'
)


def prepare(n):
    methods = ("GET", "POST", "PUT")
    statuses = (200, 201, 304, 404, 500)
    lines = [
        f'10.0.{i % 256}.{(i * 7) % 256} - user{i % 19} [29/Dec/2026:03:00:{i % 60:02d} +0000] '
        f'"{methods[i % 3]} /api/v1/items/{i % 50}?q=test HTTP/1.1" {statuses[i % 5]} {128 + (i * 13) % 4096}'
        for i in range(100)
    ]
    return (n, lines)


def run(state):
    n, lines = state
    total_bytes = 0
    status_counts = {}
    for _ in range(n):
        for line in lines:
            m = PATTERN.match(line)
            if m:
                st = m.group("status")
                status_counts[st] = status_counts.get(st, 0) + 1
                total_bytes += int(m.group("size"))
    return (total_bytes, status_counts.get("200", 0))


def verify(result, n):
    total_bytes, ok_count = result
    assert ok_count == n * 20 and total_bytes > 0, f"unexpected regex result: {result}"

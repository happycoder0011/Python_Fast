#!/usr/bin/env python3
"""Compare saved benchmark results. The first file is the reference."""
import argparse
import json
import sys
from pathlib import Path


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", nargs="+", help="JSON files produced by scripts/run.py")
    args = parser.parse_args()

    reference = {}
    reference_hashes = {}
    print(f"{'file':<40} {'workload':<16} {'variant':<22} {'n':>8} {'median ms':>10} {'RSS MiB':>9} {'speedup':>9}")
    for index, filename in enumerate(args.results):
        path = Path(filename)
        report = load(path)
        for s in report["summary"]:
            workload = s["workload"]
            key = (workload, s["n"])
            if index == 0 and key not in reference:
                reference[key] = s
                reference_hashes[key] = report.get("workload_sha256", {}).get(workload)
            base = reference.get(key)
            speed = "n/a"
            if base is not None:
                current_hash = report.get("workload_sha256", {}).get(workload)
                if reference_hashes[key] != current_hash:
                    print(f"warning: {workload} source differs in {path}; not comparing speeds", file=sys.stderr)
                elif s["execution_time_ms"]["median"]:
                    speed = f"{base['execution_time_ms']['median'] / s['execution_time_ms']['median']:.2f}x"
            print(
                f"{path.name:<40} {workload:<16} {s['variant']:<22} {s['n']:>8} "
                f"{s['execution_time_ms']['median']:>10.3f} "
                f"{s['peak_rss_bytes'] / (1024 * 1024):>9.2f} {speed:>9}"
            )
    print("Speedup > 1 means faster than the first variant of the matching workload in the first file.")


if __name__ == "__main__":
    main()

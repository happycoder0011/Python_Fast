#!/usr/bin/env python3
"""Run an experiment definition in repeated, isolated interpreter processes."""
import argparse
import datetime as dt
import hashlib
import json
import math
import os
import platform
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "scripts" / "worker.py"
RUNTIMES = (
    "baseline-release",
    "baseline-jit",
    "baseline-debug",
    "baseline-pystats",
    "experimental-release",
    "experimental-jit",
    "experimental-debug",
    "experimental-pystats",
)
MALLOCS = (
    "default", "malloc", "pymalloc", "mimalloc",
    "debug", "malloc_debug", "pymalloc_debug", "mimalloc_debug",
)
EXPERIMENT_KEYS = {"description", "workloads", "n", "repeats", "warmup", "profile", "variants"}
VARIANT_KEYS = {"name", "runtime", "malloc", "gc", "gc_threshold", "allocator", "jit"}


class LabError(Exception):
    pass


def command_output(args, cwd=None):
    try:
        p = subprocess.run(
            args, cwd=cwd, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False
        )
    except OSError:
        return None
    return p.stdout.strip() if p.returncode == 0 else None


def git_info(path):
    if not (path / ".git").exists():
        return None
    commit = command_output(["git", "-C", str(path), "rev-parse", "HEAD"])
    try:
        diff = subprocess.run(
            ["git", "-C", str(path), "diff", "HEAD", "--binary"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout
        status = subprocess.run(
            ["git", "-C", str(path), "status", "--porcelain", "--untracked-files=normal"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True,
        ).stdout.decode(errors="replace")
    except (OSError, subprocess.CalledProcessError):
        return {"commit": commit}
    return {
        "commit": commit,
        "dirty": bool(status.strip()),
        "tracked_diff_sha256": hashlib.sha256(diff).hexdigest() if diff else None,
    }


def runtime_path(runtime):
    if runtime in RUNTIMES:
        directory = ROOT / ".builds" / runtime
        for name in ("python.exe", "python"):
            candidate = directory / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
        kind = runtime.split("-", 1)[1]
        flag = " --experimental" if runtime.startswith("experimental-") else ""
        raise LabError(f"{runtime} is not built. Run: bash scripts/build.sh {kind}{flag}")
    if "/" in runtime or os.sep in runtime:
        candidate = Path(runtime).expanduser()
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.absolute()
        raise LabError(f"Interpreter not found: {candidate}")
    raise LabError(
        f"Unknown runtime '{runtime}'. Use one of {', '.join(RUNTIMES)} or a path to an interpreter."
    )


def clean_env(malloc="default", jit="default"):
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if malloc != "default":
        env["PYTHONMALLOC"] = malloc
    if jit == "on":
        env["PYTHON_JIT"] = "1"
    elif jit == "off":
        env["PYTHON_JIT"] = "0"
    return env


def run_process(args, env, timeout=300):
    try:
        p = subprocess.run(
            [str(a) for a in args],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        raise LabError(f"Timed out after {timeout}s: {shlex.join(map(str, args))}") from e
    except OSError as e:
        raise LabError(str(e)) from e
    if p.returncode != 0:
        raise LabError(
            f"Command failed ({p.returncode}): {shlex.join(map(str, args))}\n"
            f"{p.stdout[-4000:]}\n{p.stderr[-8000:]}"
        )
    return p


def safe_name(value, what):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value):
        raise LabError(f"Invalid {what}: {value!r}. Use letters, digits, '_' and '-'.")
    return value


def resolve_experiment(name):
    p = Path(name)
    if p.suffix == ".json":
        candidates = [p if p.is_absolute() else Path.cwd() / p, ROOT / p]
    else:
        candidates = [ROOT / "experiments" / (safe_name(name, "experiment") + ".json")]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise LabError(f"Experiment not found: {name}")


def positive_int(value, what, minimum=1):
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise LabError(f"{what} must be an integer >= {minimum}, got {value!r}")
    return value


def load_experiment(name):
    path = resolve_experiment(name)
    try:
        exp = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise LabError(f"{path}: {e}") from e
    if not isinstance(exp, dict):
        raise LabError(f"{path}: expected a JSON object")
    unknown = set(exp) - EXPERIMENT_KEYS
    if unknown:
        raise LabError(f"{path}: unknown fields: {', '.join(sorted(unknown))}")
    workloads = exp.get("workloads")
    variants = exp.get("variants")
    if not isinstance(workloads, list) or not workloads:
        raise LabError(f"{path}: 'workloads' must be a non-empty list")
    if not isinstance(variants, list) or not variants:
        raise LabError(f"{path}: 'variants' must be a non-empty list")
    for w in workloads:
        safe_name(w, "workload")
        if not (ROOT / "benchmarks" / f"{w}.py").is_file():
            raise LabError(f"Workload not found: benchmarks/{w}.py")
    if len(set(workloads)) != len(workloads):
        raise LabError(f"{path}: duplicate workloads")
    names = set()
    for v in variants:
        if not isinstance(v, dict):
            raise LabError(f"{path}: each variant must be an object")
        unknown = set(v) - VARIANT_KEYS
        if unknown:
            raise LabError(f"{path}: unknown variant fields: {', '.join(sorted(unknown))}")
        name_ = safe_name(v.get("name"), "variant name")
        if name_ in names:
            raise LabError(f"{path}: duplicate variant '{name_}'")
        names.add(name_)
        v.setdefault("runtime", "baseline-release")
        v.setdefault("malloc", "default")
        v.setdefault("gc", "default")
        v.setdefault("jit", "default")
        if v["malloc"] not in MALLOCS:
            raise LabError(f"Unknown malloc setting: {v['malloc']!r}")
        if v["gc"] not in ("default", "disabled"):
            raise LabError("gc must be 'default' or 'disabled'")
        if v["jit"] not in ("default", "on", "off"):
            raise LabError("jit must be 'default', 'on', or 'off'")
        threshold = v.get("gc_threshold")
        if threshold is not None:
            if not isinstance(threshold, list) or not 1 <= len(threshold) <= 3:
                raise LabError("gc_threshold must be a list of 1 to 3 integers")
            for t in threshold:
                positive_int(t, "gc_threshold", minimum=0)
        allocator = v.get("allocator")
        if allocator is not None:
            safe_name(allocator, "allocator")
            if not (ROOT / "allocators" / allocator / "allocator.c").is_file():
                raise LabError(f"Allocator not found: allocators/{allocator}/allocator.c")
    if exp.get("n") is not None:
        positive_int(exp["n"], "n")
    exp["repeats"] = positive_int(exp.get("repeats", 5), "repeats")
    exp["warmup"] = positive_int(exp.get("warmup", 1), "warmup", minimum=0)
    exp.setdefault("profile", True)
    if not isinstance(exp["profile"], bool):
        raise LabError("profile must be true or false")
    return path, exp


def build_allocator(name, python, info):
    source = ROOT / "allocators" / name / "allocator.c"
    if info["implementation"] != "CPython":
        raise LabError("C allocator extensions require CPython")
    compiler = shlex.split(os.environ.get("CC") or info.get("compiler") or "cc")
    digest = hashlib.sha256()
    digest.update(source.read_bytes())
    digest.update(str(python).encode())
    stat = python.stat()
    digest.update(f"{stat.st_mtime_ns}:{stat.st_size}".encode())
    digest.update(json.dumps([info, compiler], sort_keys=True).encode())
    directory = ROOT / ".builds" / "allocators" / digest.hexdigest()[:16]
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / ("lab_allocator" + (info.get("ext_suffix") or ".so"))
    if not target.exists():
        flags = ["-std=c11", "-O2", "-Wall", "-Wextra", "-fPIC"]
        if sys.platform == "darwin":
            flags += ["-bundle", "-undefined", "dynamic_lookup"]
        else:
            flags += ["-shared"]
        includes = [f"-I{p}" for p in info["includes"]]
        temp = directory / ("building-" + uuid.uuid4().hex + target.suffix)
        try:
            run_process(compiler + flags + includes + [str(source), "-o", str(temp)], os.environ.copy())
            temp.replace(target)
        finally:
            if temp.exists():
                temp.unlink()
    return target


def cpu_name():
    if sys.platform == "darwin":
        return command_output(["sysctl", "-n", "machdep.cpu.brand_string"])
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.lower().startswith(("model name", "hardware")):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or platform.machine()


def percentile(values, p):
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (p / 100.0)
    lo = int(math.floor(k))
    hi = int(math.ceil(k))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(values):
    return {
        "median": statistics.median(values),
        "mean": statistics.mean(values),
        "min": min(values),
        "max": max(values),
        "p95": percentile(values, 95),
        "p99": percentile(values, 99),
        "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
    }


def geomean(values):
    pos = [v for v in values if v and v > 0]
    if not pos:
        return None
    return math.exp(sum(math.log(v) for v in pos) / len(pos))


def run_experiment(name, n=None, repeats=None, output_dir=None, timeout=300):
    path, exp = load_experiment(name)
    if n is not None:
        exp["n"] = positive_int(n, "n")
    if repeats is not None:
        exp["repeats"] = positive_int(repeats, "repeats")

    runtimes = {}
    prepared = {}
    for v in exp["variants"]:
        rt = v["runtime"]
        python = runtime_path(rt)
        if rt not in runtimes:
            info = json.loads(
                run_process([python, "-s", WORKER, "--info"], clean_env(), timeout).stdout
            )
            source = None
            if rt.startswith("baseline-"):
                source = ROOT / ".cpython-baseline"
            elif rt.startswith("experimental-"):
                source = ROOT / "cpython"
            info["source"] = git_info(source) if source else None
            meta_file = python.parent / "lab-build-meta.json"
            if meta_file.is_file():
                info["build_meta"] = json.loads(meta_file.read_text())
            runtimes[rt] = info
        allocator_path = None
        if v.get("allocator"):
            allocator_path = str(build_allocator(v["allocator"], python, runtimes[rt]))
        profile_allocator_path = allocator_path
        if profile_allocator_path is None and exp["profile"] and (ROOT / "allocators" / "baseline" / "allocator.c").is_file():
            try:
                profile_allocator_path = str(build_allocator("baseline", python, runtimes[rt]))
            except LabError:
                profile_allocator_path = None
        prepared[v["name"]] = (python, allocator_path, profile_allocator_path)
        if runtimes[rt]["debug"]:
            print(
                f"Note: variant '{v['name']}' uses a debug interpreter; use it for correctness, not performance.",
                file=sys.stderr,
            )

    records = []
    summaries = []
    with tempfile.TemporaryDirectory(prefix="python-runtime-lab-") as tmp:
        tmpdir = Path(tmp)
        for workload in exp["workloads"]:
            workload_path = ROOT / "benchmarks" / f"{workload}.py"
            reference = None
            variants = exp["variants"]

            def one(v, mode, repetition):
                nonlocal reference
                python, allocator_path, profile_allocator_path = prepared[v["name"]]
                effective_allocator = profile_allocator_path if mode == "profile" else allocator_path
                request_path = tmpdir / "request.json"
                result_path = tmpdir / "result.json"
                if result_path.exists():
                    result_path.unlink()
                request = {
                    "workload_path": str(workload_path),
                    "n": exp.get("n"),
                    "variant": v,
                    "mode": mode,
                    "warmup": exp["warmup"],
                    "allocator_path": effective_allocator,
                    "output": str(result_path),
                }
                request_path.write_text(json.dumps(request))
                p = run_process(
                    [python, "-s", WORKER, request_path],
                    clean_env(v["malloc"], v["jit"]),
                    timeout,
                )
                if p.stdout:
                    print(p.stdout, end="", file=sys.stderr)
                if p.stderr:
                    print(p.stderr, end="", file=sys.stderr)
                if not result_path.exists():
                    raise LabError(f"Worker produced no result for {workload}/{v['name']}")
                data = json.loads(result_path.read_text())
                observed = json.dumps([data["n"], data["result"]], sort_keys=True)
                if reference is None:
                    reference = observed
                elif observed != reference:
                    raise LabError(
                        f"Result mismatch for {workload}/{v['name']}: "
                        f"got {observed}, expected {reference}"
                    )
                record = {
                    "runtime": v["runtime"],
                    "experiment": path.stem,
                    "workload": workload,
                    "variant": v["name"],
                    "mode": mode,
                    "repetition": repetition,
                    **data,
                }
                records.append(record)

            # Rotate variant order between repetitions to reduce ordering effects.
            for repetition in range(exp["repeats"]):
                offset = repetition % len(variants)
                for v in variants[offset:] + variants[:offset]:
                    one(v, "timing", repetition + 1)
            if exp["profile"]:
                for v in variants:
                    one(v, "profile", 1)

            control = None
            for v in variants:
                timing = [
                    r for r in records
                    if r["workload"] == workload and r["variant"] == v["name"] and r["mode"] == "timing"
                ]
                profiles = [
                    r for r in records
                    if r["workload"] == workload and r["variant"] == v["name"] and r["mode"] == "profile"
                ]
                summary = {
                    "workload": workload,
                    "variant": v["name"],
                    "runtime": v["runtime"],
                    "jit_enabled": timing[0]["jit"]["enabled"],
                    "n": timing[0]["n"],
                    "execution_time_ms": summarize([r["execution_time_ms"] for r in timing]),
                    "cold_time_ms": summarize([r["cold_time_ms"] for r in timing]),
                    "cpu_time_ms": summarize([r["cpu_time_ms"] for r in timing]),
                    "peak_rss_bytes": statistics.median(r["peak_rss_bytes"] for r in timing),
                    "delta_rss_bytes": statistics.median(r.get("delta_rss_bytes", 0) for r in timing),
                    "gc_collections": statistics.median(r["gc_collections"] for r in timing),
                    "profile": profiles[0] if profiles else None,
                }
                if v.get("allocator"):
                    summary["allocator_calls"] = {
                        key: statistics.median(r["allocator_calls"][key] for r in timing)
                        for key in timing[0]["allocator_calls"]
                    }
                if control is None:
                    control = summary
                base_time = control["execution_time_ms"]["median"]
                current = summary["execution_time_ms"]["median"]
                summary["speedup_vs_first_variant"] = base_time / current if current else None
                summaries.append(summary)

    # Aggregate geomean summary per variant across workloads
    variant_agg = []
    for v in exp["variants"]:
        vs = [s for s in summaries if s["variant"] == v["name"]]
        speedups = [s["speedup_vs_first_variant"] for s in vs if s.get("speedup_vs_first_variant")]
        slowdowns = [(1.0 / sp - 1.0) for sp in speedups] if speedups else [0.0]
        variant_agg.append({
            "variant": v["name"],
            "runtime": v["runtime"],
            "geomean_speedup_vs_first": geomean(speedups),
            "worst_case_slowdown_pct": max(slowdowns) * 100.0 if slowdowns else 0.0,
            "best_speedup": max(speedups) if speedups else None,
            "worst_speedup": min(speedups) if speedups else None,
            "geomean_peak_rss_bytes": geomean([s["peak_rss_bytes"] for s in vs]),
        })

    now = dt.datetime.now(dt.timezone.utc)
    report = {
        "schema_version": 2,
        "created_at": now.isoformat(),
        "experiment": path.stem,
        "config": exp,
        "machine": {
            "os": platform.platform(),
            "architecture": platform.machine(),
            "cpu": cpu_name(),
            "cpu_count": os.cpu_count(),
        },
        "lab_git": git_info(ROOT),
        "workload_sha256": {
            w: hashlib.sha256((ROOT / "benchmarks" / f"{w}.py").read_bytes()).hexdigest()
            for w in exp["workloads"]
        },
        "allocator_sha256": {
            v["allocator"]: hashlib.sha256((ROOT / "allocators" / v["allocator"] / "allocator.c").read_bytes()).hexdigest()
            for v in exp["variants"] if v.get("allocator")
        },
        "runtimes": runtimes,
        "summary": summaries,
        "aggregate": variant_agg,
        "runs": records,
    }
    destination = Path(output_dir) if output_dir else ROOT / "results" / "raw"
    destination.mkdir(parents=True, exist_ok=True)
    filename = f"{path.stem}-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:6]}.json"
    output = destination / filename
    output.write_text(json.dumps(report, indent=2) + "\n")
    print_summary(report)
    print(f"Saved: {output}")
    return output


def print_summary(report):
    print(f"{'workload':<24} {'variant':<22} {'median ms':>10} {'p95 ms':>10} {'RSS MiB':>9} {'speedup':>9}")
    for s in report["summary"]:
        speedup = s.get("speedup_vs_first_variant")
        speed = f"{speedup:.3f}x" if speedup is not None else "n/a"
        print(
            f"{s['workload']:<24} {s['variant']:<22} "
            f"{s['execution_time_ms']['median']:>10.3f} "
            f"{s['execution_time_ms']['p95']:>10.3f} "
            f"{s['peak_rss_bytes'] / (1024 * 1024):>9.2f} {speed:>9}"
        )
    if len(report.get("aggregate", [])) > 1:
        print("\nAggregate (geomean across workloads):")
        print(f"{'variant':<22} {'geomean':>10} {'worst':>10} {'best':>10} {'max slow%':>10}")
        for a in report["aggregate"]:
            gm = f"{a['geomean_speedup_vs_first']:.4f}x" if a["geomean_speedup_vs_first"] else "n/a"
            ws = f"{a['worst_speedup']:.3f}x" if a["worst_speedup"] else "n/a"
            bs = f"{a['best_speedup']:.3f}x" if a["best_speedup"] else "n/a"
            print(f"{a['variant']:<22} {gm:>10} {ws:>10} {bs:>10} {a['worst_case_slowdown_pct']:>+9.2f}%")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "experiment",
        nargs="?",
        default="smoke",
        help="Name in experiments/ or path to a JSON file (default: smoke)",
    )
    parser.add_argument("--n", type=int, help="Override workload size")
    parser.add_argument("--repeats", type=int, help="Override number of isolated timing runs per variant")
    parser.add_argument("--output-dir", help="Directory for JSON results (default: results/raw)")
    parser.add_argument("--timeout", type=int, default=300, help="Timeout in seconds for each process")
    parser.add_argument("--list", action="store_true", help="List available experiments and workloads")
    args = parser.parse_args()
    try:
        if args.list:
            print("Experiments:")
            for p in sorted((ROOT / "experiments").glob("*.json")):
                print(f"  {p.stem}")
            print("Workloads:")
            for p in sorted((ROOT / "benchmarks").glob("*.py")):
                if not p.name.startswith("_"):
                    print(f"  {p.stem}")
            print("Allocators:")
            for p in sorted((ROOT / "allocators").glob("*/allocator.c")):
                print(f"  {p.parent.name}")
            return 0
        run_experiment(args.experiment, args.n, args.repeats, args.output_dir, args.timeout)
    except LabError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

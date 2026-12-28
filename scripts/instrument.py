#!/usr/bin/env python3
"""Phase 2 instrumentation runner: collect CPython Py_STATS and probe hardware PMU counters.

Runs workloads on baseline-pystats (or experimental-pystats) so instrumentation stays
completely out of timing runs. Collects stats ONLY around workload.run(), excluding
interpreter startup and warmup.
"""
import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

WORKER_CODE = r'''
import gc, importlib.util, json, sys
from pathlib import Path

req = json.loads(Path(sys.argv[1]).read_text())
spec = importlib.util.spec_from_file_location("lab_workload", req["workload_path"])
mod = importlib.util.module_from_spec(spec)
sys.modules["lab_workload"] = mod
spec.loader.exec_module(mod)

n = req["n"] if req["n"] is not None else getattr(mod, "DEFAULT_N", 1000)

if not req["capture_warmup"]:
    for _ in range(req["warmup"]):
        state = mod.prepare(n) if hasattr(mod, "prepare") else n
        res = mod.run(state)
        mod.verify(res, n)
        del state, res

gc.collect()
state = mod.prepare(n) if hasattr(mod, "prepare") else n
sys._stats_off()
sys._stats_clear()
sys._stats_on()
if req["capture_warmup"]:
    for _ in range(req["warmup"]):
        res = mod.run(state)
        mod.verify(res, n)
        state = mod.prepare(n) if hasattr(mod, "prepare") else n
res = mod.run(state)
sys._stats_off()
mod.verify(res, n)
sys._stats_dump()
'''


def probe_hardware_counters():
    """Probe whether Linux perf hardware PMU counters are available on this host."""
    perf = shutil.which("perf")
    if not perf:
        return {"available": False, "reason": "perf binary not installed", "events": {}}
    p = subprocess.run(
        [perf, "stat", "-x,", "-e", "cycles,instructions,cache-misses", "--", "true"],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    events = {}
    supported = False
    for line in p.stderr.splitlines():
        parts = [c.strip() for c in line.split(",")]
        if len(parts) >= 3 and parts[2]:
            val = parts[0]
            name = parts[2]
            is_ok = val not in ("<not supported>", "<not counted>", "")
            events[name] = {"supported": is_ok, "sample_value": val}
            if is_ok:
                supported = True
    return {
        "available": supported,
        "reason": None if supported else "PMU hardware counters not exposed by this kernel/VM (<not supported>)",
        "perf_path": perf,
        "events": events,
    }


def parse_pystats_file(path):
    """Parse CPython's key: value pystats dump into structured metrics."""
    raw = {}
    for line in path.read_text(errors="replace").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        k = k.strip()
        v = v.strip()
        try:
            raw[k] = int(v)
        except ValueError:
            pass

    op_exec = {}
    spec_totals = {"hit": 0, "miss": 0, "deopt": 0, "success": 0, "failure": 0, "deferred": 0}
    spec_by_op = {}
    for k, v in raw.items():
        if v == 0:
            continue
        m = re.fullmatch(r"opcode\[([^\]]+)\]\.execution_count", k)
        if m:
            op_exec[m.group(1)] = v
            continue
        m = re.fullmatch(r"opcode\[([^\]]+)\]\.specialization\.(hit|miss|deopt|success|failure|deferred)", k)
        if m:
            op, field = m.group(1), m.group(2)
            spec_totals[field] += v
            spec_by_op.setdefault(op, {})[field] = v

    total_bytecodes = sum(op_exec.values())
    top_bytecodes = sorted(op_exec.items(), key=lambda kv: kv[1], reverse=True)[:15]
    hm = spec_totals["hit"] + spec_totals["miss"]
    spec_hit_rate = (spec_totals["hit"] / hm) if hm > 0 else None

    calls = {}
    for k, v in raw.items():
        if k.startswith("Calls") or k.startswith("Frame"):
            calls[k] = v

    objects = {}
    for k, v in raw.items():
        if k.startswith("Object ") or "incref" in k.lower() or "decref" in k.lower() or "freelist" in k.lower() or "Type cache" in k:
            objects[k] = v

    jit = {}
    uop_exec = {}
    uop_miss = {}
    for k, v in raw.items():
        if v == 0:
            continue
        if (k.startswith("Optimization ") or k.startswith("JIT ") or k.startswith("Optimizer ")
                or k.startswith("Side exit ") or "trace" in k.lower() or "uop" in k.lower() or "executor" in k.lower()):
            m1 = re.fullmatch(r"uops?\[([^\]]+)\]\.execution_count", k)
            m2 = re.fullmatch(r"uops?\[([^\]]+)\]\.(?:specialization\.)?miss", k)
            if m1:
                uop_exec[m1.group(1)] = v
            elif m2:
                uop_miss[m2.group(1)] = v
            elif not k.startswith("opcode["):
                jit[k] = v

    gc_stats = {k: v for k, v in raw.items() if k.startswith("GC[")}

    return {
        "total_bytecodes": total_bytecodes,
        "top_bytecodes": [
            {"opcode": op, "count": cnt, "share_pct": round(cnt * 100.0 / total_bytecodes, 2) if total_bytecodes else 0.0}
            for op, cnt in top_bytecodes
        ],
        "specialization": {
            "totals": spec_totals,
            "hit_rate": round(spec_hit_rate, 4) if spec_hit_rate is not None else None,
            "top_deopt_opcodes": sorted(
                (
                    (op, d.get("deopt", 0), d.get("miss", 0), d.get("hit", 0))
                    for op, d in spec_by_op.items()
                    if d.get("deopt", 0) or d.get("miss", 0)
                ),
                key=lambda x: x[1] + x[2],
                reverse=True,
            )[:10],
        },
        "calls": calls,
        "objects_and_refcounts": objects,
        "jit": {
            "summary": jit,
            "total_uops_executed": sum(uop_exec.values()),
            "total_uop_misses": sum(uop_miss.values()),
            "trace_counters": {
                "trace_entries": jit.get("Optimization traces executed", 0),
                "traces_created": jit.get("Optimization traces created", 0),
                "attempts": jit.get("Optimization attempts", 0),
                "uops_executed": jit.get("Optimization uops executed", 0),
                "avg_uops_per_entry": round(
                    jit.get("Optimization uops executed", 0) / jit["Optimization traces executed"], 2
                ) if jit.get("Optimization traces executed", 0) > 0 else 0.0,
                "side_exits_exit_trace": sum(c for u, c in uop_exec.items() if u.startswith("_EXIT_TRACE")),
                "side_exits_cold_exit": sum(c for u, c in uop_exec.items() if u.startswith("_COLD_EXIT")),
                "side_exits_cold_dynamic_exit": sum(c for u, c in uop_exec.items() if u.startswith("_COLD_DYNAMIC_EXIT")),
                "side_exits_deopt": sum(c for u, c in uop_exec.items() if u.startswith("_DEOPT")),
                "side_exit_zero_progress": jit.get("Side exit zero progress", 0),
                "side_exit_deep_chain": jit.get("Side exit deep chain", 0),
                "jit_compile_time_ns": jit.get("JIT compile time ns", 0),
                "optimizer_time_ns": jit.get("Optimizer time ns", 0),
                "optimizer_attempts": jit.get("Optimization optimizer attempts", 0),
                "optimizer_successes": jit.get("Optimization optimizer successes", 0),
                "jit_code_size": jit.get("JIT code size", 0),
                "jit_total_memory_size": jit.get("JIT total memory size", 0),
                "top_guard_misses": [
                    {"uop": u, "misses": c}
                    for u, c in sorted(uop_miss.items(), key=lambda kv: kv[1], reverse=True)[:8]
                ],
            },
            "top_uops": [
                {"uop": u, "count": c}
                for u, c in sorted(uop_exec.items(), key=lambda kv: kv[1], reverse=True)[:10]
            ],
        },
        "gc": gc_stats,
    }


def collect_one(python, workload_name, n, jit_mode, warmup=1, capture_warmup=True):
    workload_path = ROOT / "benchmarks" / f"{workload_name}.py"
    if not workload_path.is_file():
        raise SystemExit(f"error: workload not found: {workload_path}")

    stats_dir = Path("/tmp/py_stats")
    stats_dir.mkdir(parents=True, exist_ok=True)
    for old in stats_dir.glob("*.txt"):
        old.unlink()

    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHON_JIT"] = "1" if jit_mode == "on" else "0"

    with tempfile.TemporaryDirectory(prefix="lab-pystats-") as tmp:
        req_path = Path(tmp) / "req.json"
        worker_path = Path(tmp) / "pystats_worker.py"
        worker_path.write_text(WORKER_CODE)
        req_path.write_text(json.dumps({
            "workload_path": str(workload_path),
            "n": n,
            "warmup": warmup,
            "capture_warmup": capture_warmup,
        }))
        p = subprocess.run(
            [str(python), "-s", str(worker_path), str(req_path)],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=300,
        )
        if p.returncode != 0:
            return {
                "error": f"interpreter exited with code {p.returncode}",
                "stderr": p.stderr.strip()[-1000:],
            }

    dumped = sorted(stats_dir.glob("*.txt"))
    if not dumped:
        raise SystemExit(f"error: no pystats dump produced for {workload_name}")
    parsed = parse_pystats_file(dumped[-1])
    for f in dumped:
        f.unlink()
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workloads", nargs="+", help="Workload names in benchmarks/ (without .py)")
    parser.add_argument("--runtime", default="baseline-pystats", help="Runtime in .builds/ (default: baseline-pystats)")
    parser.add_argument("--jit", choices=["off", "on", "both"], default="both", help="Collect with JIT off, on, or both")
    parser.add_argument("--n", type=int, default=None, help="Override workload size")
    parser.add_argument("--output", help="Output JSON path (default: results/raw/instrument-<ts>.json)")
    args = parser.parse_args()

    directory = ROOT / ".builds" / args.runtime
    python = directory / "python.exe"
    if not python.exists():
        python = directory / "python"
    if not python.is_file():
        raise SystemExit(f"error: {args.runtime} not built. Run: bash scripts/build.sh pystats")

    hw = probe_hardware_counters()
    modes = ["off", "on"] if args.jit == "both" else [args.jit]

    results = {}
    for w in args.workloads:
        results[w] = {}
        for m in modes:
            print(f"[pystats] {w} (JIT={m})...", flush=True)
            results[w][f"jit_{m}"] = collect_one(python, w, args.n, m)

    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "created_at": now.isoformat(),
        "runtime": args.runtime,
        "hardware_counters": hw,
        "workloads": results,
    }
    out = Path(args.output) if args.output else ROOT / "results" / "raw" / f"instrument-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"Saved: {out}")


if __name__ == "__main__":
    main()

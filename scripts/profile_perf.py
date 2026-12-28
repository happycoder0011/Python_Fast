#!/usr/bin/env python3
"""Phase 3 sampling profiler: classify CPU time into execution buckets and compute Amdahl bounds.

Uses Linux perf record -e cpu-clock (software sampling, works in VMs without PMU hardware
counters) and perf report --stdio --no-children (self-time attribution so shares sum to ~100%).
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

BUCKET_RULES = [
    ("garbage_collection", re.compile(
        r"^(gc_collect|deduce_unreachable|visit_decref|visit_reachable|update_refs|"
        r"subtract_refs|move_unreachable|delete_garbage|finalize_garbage|gc_alloc|"
        r"PyObject_GC_|_PyObject_GC_|_PyGC_|.*_traverse$)", re.I
    )),
    ("reference_counting", re.compile(
        r"^(_Py_Dealloc|_Py_NewReference|_Py_NegativeRefcount|Py_IncRef|Py_DecRef|_Py_Refcnt|"
        r"Py_INCREF|Py_DECREF|_Py_ForgetReference|_PyStackRef_)"
    )),
    ("object_allocation", re.compile(
        r"^(pymalloc_|_PyObject_Malloc|_PyObject_Calloc|_PyObject_Realloc|_PyObject_Free|"
        r"PyObject_Malloc|PyObject_Free|PyMem_|_PyMem_|mi_|_mi_|"
        r"malloc|calloc|realloc|free|cfree|_int_malloc|_int_free|__libc_malloc|__libc_free|"
        r"PyType_GenericAlloc|_PyType_AllocNoTrack|_PyObject_New|_PyObject_NewVar|.*_dealloc$|.*_ExactDealloc|PyDict_New|dict_new_presized|_PyDict_FromItems|dictkeys_decref|"
        r".*_new$|new_dict|new_keys_object|PyTuple_New|PyList_New|PyUnicode_New|PySlice_New|"
        r"PyLong_From|PyFloat_From|_PyFloat_From|_PyUnicode_From|_PyTuple_FromArray|"
        r"_PyList_FromArray|_Py_BuildMap|allocate_from_new_pool)"
    )),
    ("function_calls", re.compile(
        r"^(_PyObject_Vectorcall|_PyFunction_Vectorcall|_Py_VectorCall|_PyObject_FastCall|"
        r"PyObject_Call|cfunction_vectorcall|method_vectorcall|slot_tp_call|type_call|object_init|"
        r"_PyEval_FramePushAndInit|_PyEvalFramePushAndInit|_PyEval_FrameClear|_PyFrame_Clear|"
        r"_PyEval_Vector|PyCFunction_|_PyObject_MakeTpCall|builtin_)"
    )),
    ("dynamic_type_checks", re.compile(
        r"^(_PyType_Lookup|_PyObject_GenericGetAttr|PyObject_GenericGetAttr|PyObject_GetAttr|"
        r"_PyObject_GetMethod|_Py_Specialize_|PyType_IsSubtype|PyObject_RichCompare|"
        r"PyObject_IsInstance|lookdict|unicodekeys_lookup|_Py_dict_lookup|_PyDict_GetItem|PyDict_GetItem|"
        r"_PyDict_Subscript|dict_subscript|PyMapping_|PyObject_Hash|unicode_hash|pysiphash|"
        r"descriptor_get|member_get|slot_tp_getattr|compactlongs_guard)"
    )),
    ("interpreter_dispatch", re.compile(
        r"^(_PyEval_EvalFrameDefault|_TAIL_CALL_|PyEval_EvalCode|_PyEval_EvalFrame|"
        r"_Py_Tier2|_PyOptimizer_|_PyJit_|jit_)"
    )),
    ("actual_computation", re.compile(
        r"^(long_|l_mod|_PyCompactLong_|compactlong|PyNumber_|_PyNumber_|"
        r"x_add|x_sub|x_mul|x_div|k_mul|float_|_Py_dg_dtoa|unicode_|_PyUnicodeWriter|"
        r"list_|dict_|insert_to_emptydict|insert_combined_dict|_PyDict_SetItem|PyDict_SetItem|PyDict_SetDefault|setitem_take2|"
        r"set_|tuple_|PySlice_Unpack|bytearray_|bytes_|sre_|_sre_|match|search|scan|"
        r"encode_|encoder_|ascii_escape|decode_|json_|math_|"
        r"__ieee754_|sqrt|sin|cos|exp|log|pow|memcpy|memmove|memset|memcmp|__mem)"
    )),
]


JIT_UOP_RULES = [
    ("interpreter_dispatch", re.compile(
        r"^jit::(_START_EXECUTOR|_EXIT_TRACE|_COLD_EXIT|_COLD_DYNAMIC_EXIT|_DEOPT|"
        r"_DYNAMIC_EXIT|_TIER2_RESUME|_CHECK_VALIDITY|_CHECK_PERIODIC|_MAKE_WARM|__trampoline)"
    )),
    ("dynamic_type_checks", re.compile(
        r"^jit::(_GUARD_|_CHECK_)"
    )),
    ("object_allocation", re.compile(
        r"^jit::(_BUILD_LIST|_BUILD_TUPLE|_BUILD_MAP|_BUILD_SET|_BUILD_SLICE|_BUILD_STRING|"
        r"_LIST_APPEND|_LIST_EXTEND|_DICT_UPDATE|_ALLOCATE|_CREATE_INIT_FRAME|_INIT_CALL|"
        r"_CALL_ALLOC_AND_ENTER_INIT|_MAKE_FUNCTION|_MAKE_CELL)"
    )),
    ("reference_counting", re.compile(
        r"^jit::(_DECREF|_INCREF|_POP_TOP_INT|_POP_TOP_FLOAT|_POP_TOP_NOP|_REPLACE_WITH_TRUE)"
    )),
    ("function_calls", re.compile(
        r"^jit::(_CALL_|_PUSH_FRAME|_RETURN_|_SAVE_RETURN_OFFSET|_POP_FRAME|_PY_FRAME|_SET_FUNCTION)"
    )),
    ("actual_computation", re.compile(
        r"^jit::_"
    )),
]

ALL_BUCKETS = [
    "interpreter_dispatch",
    "dynamic_type_checks",
    "function_calls",
    "object_allocation",
    "reference_counting",
    "garbage_collection",
    "actual_computation",
    "other_unclassified",
]

DRIVER_CODE = r'''
import gc, importlib.util, sys

workload_path, n_str, loops_str = sys.argv[1], sys.argv[2], sys.argv[3]
spec = importlib.util.spec_from_file_location("lab_workload", workload_path)
mod = importlib.util.module_from_spec(spec)
sys.modules["lab_workload"] = mod
spec.loader.exec_module(mod)

n = int(n_str) if n_str != "None" else getattr(mod, "DEFAULT_N", 1000)
loops = int(loops_str)

state = mod.prepare(n) if hasattr(mod, "prepare") else n
res = mod.run(state)
mod.verify(res, n)

for _ in range(loops):
    state = mod.prepare(n) if hasattr(mod, "prepare") else n
    res = mod.run(state)
'''


def classify_symbol(symbol, dso):
    clean = symbol.split("@")[0].strip()
    if clean.startswith("[.] ") or clean.startswith("[k] "):
        clean = clean[4:].strip()
    if clean.startswith("jit::"):
        for bucket, pattern in JIT_UOP_RULES:
            if pattern.search(clean):
                return bucket
        return "other_unclassified"
    for bucket, pattern in BUCKET_RULES:
        if pattern.search(clean):
            return bucket
    return "other_unclassified"


def amdahl_bounds(buckets):
    bounds = {}
    for b, pct in buckets.items():
        f = pct / 100.0
        s_2x = 1.0 / ((1.0 - f) + f / 2.0) if f < 1.0 else 2.0
        s_inf = (1.0 / (1.0 - f)) if f < 0.999 else None
        bounds[b] = {
            "share_pct": round(pct, 2),
            "amdahl_2x_speedup": round(s_2x, 4),
            "amdahl_2x_gain_pct": round((s_2x - 1.0) * 100.0, 2),
            "amdahl_inf_speedup": round(s_inf, 4) if s_inf else None,
            "amdahl_inf_gain_pct": round((s_inf - 1.0) * 100.0, 2) if s_inf else None,
        }
    return bounds


def profile_workload(python, workload_name, n, loops, jit_mode, freq=997, jit_perf_map=False):
    perf = shutil.which("perf")
    if not perf:
        raise SystemExit("error: perf is not installed")
    workload_path = ROOT / "benchmarks" / f"{workload_name}.py"
    if not workload_path.is_file():
        raise SystemExit(f"error: workload not found: {workload_path}")

    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if jit_mode == "on":
        env["PYTHON_JIT"] = "1"
    elif jit_mode == "off":
        env["PYTHON_JIT"] = "0"
    if jit_perf_map:
        env["PYTHON_JIT_PERF_MAP"] = "1"

    with tempfile.TemporaryDirectory(prefix="lab-perf-") as tmp:
        driver = Path(tmp) / "driver.py"
        driver.write_text(DRIVER_CODE)
        perf_data = Path(tmp) / "perf.data"

        rec = subprocess.run(
            [
                perf, "record", "-e", "cpu-clock", "-F", str(freq),
                "-o", str(perf_data), "--",
                str(python), "-s", str(driver), str(workload_path), str(n), str(loops),
            ],
            cwd=ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=300,
        )
        if rec.returncode != 0:
            raise SystemExit(f"perf record failed for {workload_name}:\n{rec.stderr}")

        rep = subprocess.run(
            [
                perf, "report", "--stdio", "--no-children", "--percent-limit", "0.05",
                "-i", str(perf_data),
            ],
            cwd=ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        if rep.returncode != 0:
            raise SystemExit(f"perf report failed for {workload_name}:\n{rep.stderr}")
        if jit_perf_map:
            for mf in Path("/tmp").glob("perf-*.map"):
                try:
                    mf.unlink()
                except OSError:
                    pass

    buckets = {b: 0.0 for b in ALL_BUCKETS}
    top_symbols = []
    samples = None
    for line in rep.stdout.splitlines():
        m_s = re.search(r"Samples:\s+(\d+[KMG]?)", line)
        if m_s:
            samples = m_s.group(1)
        m = re.match(r"^\s*([0-9]+\.[0-9]+)%\s+\S+\s+(.+?)\s+(\[.\]\s+.+)$", line)
        if not m:
            continue
        pct = float(m.group(1))
        dso = m.group(2)
        sym = m.group(3)
        bucket = classify_symbol(sym, dso)
        buckets[bucket] += pct
        if len(top_symbols) < 15:
            top_symbols.append({"pct": pct, "dso": dso, "symbol": sym, "bucket": bucket})

    total_classified = sum(buckets.values())
    if total_classified < 100.0:
        buckets["other_unclassified"] += max(0.0, 100.0 - total_classified)

    return {
        "samples": samples,
        "buckets_pct": {k: round(v, 2) for k, v in buckets.items()},
        "amdahl": amdahl_bounds(buckets),
        "top_symbols": top_symbols,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workloads", nargs="+", help="Workload names in benchmarks/")
    parser.add_argument("--runtime", default="baseline-release", help="Runtime in .builds/")
    parser.add_argument("--jit", choices=["default", "off", "on"], default="default")
    parser.add_argument("--n", type=int, default=None)
    parser.add_argument("--loops", type=int, default=10, help="Repeat loops inside driver to gather enough samples")
    parser.add_argument("--freq", type=int, default=997, help="Sampling frequency in Hz")
    parser.add_argument("--jit-perf-map", action="store_true", help="Enable PYTHON_JIT_PERF_MAP=1 for per-uop JIT symbolization")
    parser.add_argument("--output", help="Output JSON path")
    args = parser.parse_args()

    directory = ROOT / ".builds" / args.runtime
    python = directory / "python.exe"
    if not python.exists():
        python = directory / "python"
    if not python.is_file():
        raise SystemExit(f"error: {args.runtime} not built")

    out_data = {}
    for w in args.workloads:
        print(f"[perf] {w} ({args.runtime}, jit={args.jit})...", flush=True)
        out_data[w] = profile_workload(python, w, args.n, args.loops, args.jit, args.freq, args.jit_perf_map)

    mean_buckets = {
        b: round(sum(out_data[w]["buckets_pct"][b] for w in out_data) / len(out_data), 2)
        for b in ALL_BUCKETS
    }
    now = dt.datetime.now(dt.timezone.utc)
    payload = {
        "created_at": now.isoformat(),
        "runtime": args.runtime,
        "jit": args.jit,
        "event": "cpu-clock",
        "freq_hz": args.freq,
        "methodology_caveats": [
            "Self-time attribution (--no-children) avoids double-counting so shares sum to ~100%.",
            "In CPython, Py_INCREF/Py_DECREF and fast-path type checks are frequently inlined into _PyEval_EvalFrameDefault and _TAIL_CALL_* handlers; therefore interpreter_dispatch includes inlined refcount and fast-path check overhead.",
            "Hardware PMU events (cycles, instructions, cache-misses) are unavailable in this VM; cpu-clock software sampling measures time share rather than IPC or cache-miss stalls.",
        ],
        "mean_buckets_pct": mean_buckets,
        "mean_amdahl": amdahl_bounds(mean_buckets),
        "workloads": out_data,
    }
    out = Path(args.output) if args.output else ROOT / "results" / "raw" / f"perf-{args.runtime}-{now.strftime('%Y%m%dT%H%M%SZ')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2) + "\n")

    print("\nMean CPU time breakdown across workloads:")
    print(f"{'bucket':<24} {'share%':>8} {'Amdahl 2x':>11} {'Amdahl inf':>11}")
    for b in ALL_BUCKETS:
        a = payload["mean_amdahl"][b]
        inf = f"+{a['amdahl_inf_gain_pct']:.1f}%" if a["amdahl_inf_gain_pct"] is not None else "n/a"
        print(f"{b:<24} {a['share_pct']:>7.2f}% {a['amdahl_2x_gain_pct']:>+10.2f}% {inf:>11}")
    print(f"Saved: {out}")


if __name__ == "__main__":
    main()

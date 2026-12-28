"""Internal worker: execute one workload in this isolated process."""
import gc
import importlib.util
import json
import platform
import resource
import sys
import sysconfig
import time
import tracemalloc
from pathlib import Path


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def peak_rss():
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/status", encoding="ascii") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        return int(line.split()[1]) * 1024
        except OSError:
            pass
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # macOS reports bytes; Linux and other Unix systems report KiB.
    return int(value if sys.platform == "darwin" else value * 1024)


def runtime_info():
    return {
        "executable": sys.executable,
        "implementation": platform.python_implementation(),
        "version": platform.python_version(),
        "debug": bool(sysconfig.get_config_var("Py_DEBUG")),
        "compiler": sysconfig.get_config_var("CC"),
        "compiler_flags": {
            key: sysconfig.get_config_var(key)
            for key in ("CONFIG_ARGS", "CFLAGS", "PY_CFLAGS", "PY_CFLAGS_NODIST", "LDFLAGS")
        },
        "includes": sorted(set(
            p for p in (
                sysconfig.get_paths().get("include"),
                sysconfig.get_paths().get("platinclude"),
            ) if p
        )),
        "ext_suffix": sysconfig.get_config_var("EXT_SUFFIX"),
        "gil_enabled": sys._is_gil_enabled() if hasattr(sys, "_is_gil_enabled") else None,
    }


def execute(workload, n):
    state = workload.prepare(n) if hasattr(workload, "prepare") else n
    return state


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "--info":
        print(json.dumps(runtime_info()))
        return

    request = json.loads(Path(sys.argv[1]).read_text())
    workload = load("lab_workload", request["workload_path"])
    n = request["n"]
    if n is None:
        n = getattr(workload, "DEFAULT_N", 1000)
    variant = request["variant"]
    mode = request["mode"]

    allocator = None
    if request.get("allocator_path"):
        allocator = load("lab_allocator", request["allocator_path"])
        allocator.install()

    try:
        for _ in range(request["warmup"]):
            state = execute(workload, n)
            result = workload.run(state)
            workload.verify(result, n)
            del state, result

        gc.collect()
        if variant.get("gc_threshold") is not None:
            gc.set_threshold(*variant["gc_threshold"])
        if variant.get("gc", "default") == "disabled":
            gc.disable()

        state = execute(workload, n)
        before_stats = gc.get_stats()
        pauses = []
        started = [0]

        def on_gc(phase, info):
            if phase == "start":
                started[0] = time.perf_counter_ns()
            elif phase == "stop":
                pauses.append((time.perf_counter_ns() - started[0]) / 1e6)

        alloc_before = allocator.stats() if allocator else None
        if mode == "profile":
            gc.callbacks.append(on_gc)
            tracemalloc.start()

        cpu_start = time.process_time_ns()
        wall_start = time.perf_counter_ns()
        result = workload.run(state)
        wall_end = time.perf_counter_ns()
        cpu_end = time.process_time_ns()

        alloc_after = allocator.stats() if allocator else None
        traced = None
        if mode == "profile":
            current, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            gc.callbacks.remove(on_gc)
            traced = {"traced_peak_bytes": peak, "traced_current_bytes": current}

        after_stats = gc.get_stats()
        rss = peak_rss()
        workload.verify(result, n)

        output = {
            "n": n,
            "result": result,
            "execution_time_ms": (wall_end - wall_start) / 1e6,
            "cpu_time_ms": (cpu_end - cpu_start) / 1e6,
            "peak_rss_bytes": rss,
            "gc_collections": sum(a["collections"] - b["collections"] for a, b in zip(after_stats, before_stats)),
            "gc_collected_objects": sum(a["collected"] - b["collected"] for a, b in zip(after_stats, before_stats)),
            "gc_uncollectable": sum(a["uncollectable"] - b["uncollectable"] for a, b in zip(after_stats, before_stats)),
            "gc_enabled": gc.isenabled(),
            "gc_threshold": list(gc.get_threshold()),
        }
        if traced is not None:
            output.update(traced)
            output["gc_time_ms"] = sum(pauses)
            output["gc_max_pause_ms"] = max(pauses, default=0.0)
        if allocator:
            output["allocator_calls"] = {
                key: alloc_after[key] - alloc_before[key] for key in alloc_after
            }
        Path(request["output"]).write_text(json.dumps(output))
    finally:
        if allocator:
            allocator.uninstall()


if __name__ == "__main__":
    main()

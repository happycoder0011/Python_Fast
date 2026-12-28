# Instrumentation & Profiling Notes

## Phase 2: `scripts/instrument.py` (`Py_STATS`)

- Uses a dedicated `baseline-pystats` build (`--enable-pystats --enable-experimental-jit=yes`) so instrumentation overhead never touches timing runs.
- Calls `sys._stats_clear()`, `sys._stats_on()`, `sys._stats_off()`, and `sys._stats_dump()` strictly around `workload.run()`, excluding interpreter startup.
- Collects: bytecode execution frequencies, PEP 659 specialization hit/miss/deopt rates, JIT compilation attempts/traces/executions/uops/code size, function-call counts, heap & freelist allocations/frees, mortal & immortal refcount operations, and GC stats.
- Automatically probes Linux `perf stat -e cycles,instructions,cache-misses` and reports `available: false` when the host VM does not expose PMU hardware counters.

## Phase 3: `scripts/profile_perf.py` (`perf` sampling)

- Uses `perf record -e cpu-clock -F 997` (software clock sampling, works in VMs without PMU hardware counters) and `perf report --stdio --no-children` (self-time so buckets sum to 100%).
- Classifies symbols into: `interpreter_dispatch`, `dynamic_type_checks`, `function_calls`, `object_allocation`, `reference_counting`, `garbage_collection`, `actual_computation`, and `other_unclassified`, and computes Amdahl 2x and $\infty$x upper bounds.
- **Caveats**: CPython inlines `Py_INCREF`/`Py_DECREF`, fast-path type checks, and inlined Python frame pushes inside `_PyEval_EvalFrameDefault` / `_TAIL_CALL_*`. In JIT mode, anonymous JIT code pages appear in `other_unclassified` unless a `perf-<pid>.map` symbol map is enabled.

## Optional External Tools

For Memray, `pyperf`, or the full upstream `pyperformance` suite, install into an isolated venv:

```bash
uv venv --python .builds/baseline-release/python .venv
uv pip install --python .venv/bin/python memray pyperf pyperformance
```

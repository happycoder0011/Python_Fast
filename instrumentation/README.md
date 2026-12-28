# Instrumentation

The built-in harness uses only the Python standard library.

- `peak_rss_bytes` is the peak resident memory of the entire worker process, including interpreter startup and warmup. It is not the memory used by the workload alone.
- `traced_peak_bytes` and `traced_current_bytes` come from tracemalloc in a separate profiled process. They are not cumulative allocated bytes and do not represent total process memory.
- `gc_time_ms` and `gc_max_pause_ms` are recorded only in the profiled run.
- The counting wrapper in `allocators/baseline/` sees only calls through `PYMEM_DOMAIN_OBJ`. It does not count every Python object: CPython can reuse objects through internal free lists, and some allocations use other memory domains. Its counters also add overhead.
- Hardware performance counters are not collected.

## Optional tools

To try Memray, pyperf, or pyperformance later, create a separate environment for the release interpreter:

```bash
uv venv --python .builds/baseline-release/python .venv
uv pip install --python .venv/bin/python memray pyperf
.venv/bin/memray run --output results/reports/smoke.memray -c "import sys; sys.path.insert(0, 'benchmarks'); import smoke; smoke.run(20000)"
```

pyperformance can be installed the same way for broader application benchmarks. Keep profiling runs separate from performance measurements.

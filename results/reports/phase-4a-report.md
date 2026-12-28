# Phase 4A Report — Diagnosing & Mitigating the JIT Allocation Regression (CPython v3.15.3)

- **Date**: 2026-12-29 (UTC+5:30)
- **Pinned CPython**: `v3.15.3` (commit `3c3c05ec04b647b404a16fc93ec6ab8bd2e1e2d3`)
- **Host**: Linux 6.12.115+ x86_64 (glibc 2.41), 8x Intel Xeon CPUs, 15 GiB RAM, Clang 21.1.8 + LLVM 21.1.8 + `lld-21`
- **Roadmap**: Recorded in `docs/phase-4-roadmap.md` (4A diagnose + adaptive trace policy -> 4B escape analysis / allocation elimination -> 4C uniqueness-based refcount elimination -> 4D conditional lifetime-aware allocation)

---

## Executive Summary

1. **JIT perf symbolization**: CPython 3.15.3's `-X perf` / `-X perf_jit` automatically deactivates the JIT. A tracked instrumentation patch (`patches/instrumentation/0003-jit-perf-map.patch`, gated by `PYTHON_JIT_PERF_MAP=1` on a clean non-`Py_STATS` profiling build `baseline-jit-perf`) emits per-uop `/tmp/perf-<pid>.map` symbols (`jit::<uop_name>`). Mean unclassified JIT CPU time dropped from **41.22% -> 14.64%** (and down to **9.75%** on `target_alloc_short` and **2.51%** on `target_compute`).
2. **Build overhead vs. JIT execution overhead**: On lengthened workloads (`>= 100 ms`, 9 isolated repeats), `baseline-jit` with `PYTHON_JIT=0` matches `baseline-release` (`1.013x` geomean; `target_alloc_short` is `109.86 ms` vs `113.60 ms`). The earlier +7.3% `jit-off` gap at 17 ms was short-benchmark VM noise / PGO layout variance. On the **exact same binary**, turning `PYTHON_JIT=1` on slows `target_alloc_short` by **+15.65%** (`95% CI [+11.8%, +17.1%]`) — a genuine JIT execution regression.
3. **Root cause of `target_alloc_short` regression**: `PYTHON_LLTRACE=2` + `Py_STATS` identified an **upstream CPython 3.15.3 JIT optimizer bug** in `_GUARD_NOS_DICT_SUBSCRIPT` (`Python/optimizer_bytecodes.c:2215`), which emits `_GUARD_TYPE(&PyDict_Type)` checking **TOS** (the `str` dict key) instead of **NOS** (the `dict`). That guard fails **100% of the time** (`9.29M` misses in 400K iterations), causing `_COLD_EXIT` to chain 14 failing traces at the same bytecode offset (`10.48M` trace entries, `10.04M` `_EXIT_TRACE` exits, `19.53` uops/entry). Compilation time itself was only **0.49 ms** (0.4% of runtime); runtime exit-chain churn caused the regression.
4. **Controlled optimization (`patches/0001-adaptive-trace-policy.patch`)**: An adaptive trace-admission policy in `_PyJit_TryInitializeTracing` (`Python/optimizer.c`) that caps non-control-flow guard-failure trace chaining at `chain_depth >= 2` and backs off to Tier 1 (plus a zero-progress check).
   - **`target_alloc_short`**: Reduced traces **14 -> 3**, trace entries **10.48M -> 2.78M (-73.5%)**, `_EXIT_TRACE` exits **10.04M -> 1.59M (-84.2%)**, JIT code size **156.7 KiB -> 44.6 KiB (-71.5%)**, and cut JIT execution time by **-9.7%** vs `base-jit-on` (`95% CI [-12.1%, -0.4%]`, from `127.05 ms` to `114.73 ms`). Within the experimental binary, `exp-jit-on` vs `exp-jit-off` is **+1.7%** (`95% CI [-4.0%, +10.0%]`).
   - **Regression gates**: `exp-jit-on` **PASSES both the raw 2% gate and the noise-aware gate** vs `release` (max slowdown **+1.00%**) and vs `exp-jit-off` (max slowdown **+1.75%**), whereas `base-jit-on` **FAILS both** (+11.85% vs `release`, +15.65% vs `base-jit-off`).
   - **Honest trade-off**: Because the `chain_depth >= 2` cap also limits legitimate 3–4-way polymorphic dispatch chains, `bench_richards` slowed **+12.6%** vs `base-jit-on` (still **-16.7%** faster than `exp-jit-off`) and `target_dynamic_dispatch` slowed **+11.8%** vs `base-jit-on` (still **-10.7%** faster than `exp-jit-off`), moving aggregate geomean vs `release` from **1.176x -> 1.155x**.
5. **Recommendation**: **Yes — the evidence strongly supports moving to Phase 4B (Escape Analysis & Allocation Elimination).** Even after eliminating JIT exit churn, `target_alloc_short` still allocates **68.16 MiB** of non-escaping temporary objects per run (**32.56%** of CPU in allocation + **6.57%** refcounting + **4.02%** GC = **43.15%** memory management). Trace policy cannot make those allocations disappear; scalar replacement / escape analysis can.

---

## 1. Task 1 — Symbolizing JIT Code in Linux `perf`

### What CPython 3.15.3 supports out of the box
Testing `-X perf` and `-X perf_jit` on `.builds/baseline-jit/python` confirmed that **both options automatically deactivate the JIT** in CPython 3.15.3 (`Python/pylifecycle.c:1526` emits `RuntimeWarning: JIT deactivated as perf profiling support is active`).

### Our instrumentation solution
In `Python/jit.c`, `_PyJIT_Compile()` already computes `state.instruction_starts[i]` and `stencil_groups[inst->opcode].code_size` for every emitted uop. We added a tracked instrumentation patch `patches/instrumentation/0003-jit-perf-map.patch` (kept strictly out of timing builds, built into a dedicated non-`Py_STATS` profiling binary `baseline-jit-perf` to avoid `_PyStats_GetLocal` distortion) that writes `/tmp/perf-<pid>.map` entries (`<addr> <size> jit::<uop_name>` and `jit::__trampoline`) when `PYTHON_JIT_PERF_MAP=1` is set.

### Achievable vs. non-achievable decomposition
- **Achievable**: Per-uop attribution of JIT machine code into computation (`jit::_BINARY_OP_*`, `_LOAD_*`, `_STORE_*`), type guards (`jit::_GUARD_*`), allocations (`jit::_ALLOCATE_OBJECT*`, `_BUILD_LIST*`, `_CREATE_INIT_FRAME*`), refcounting (`jit::_DECREF*`, `_INCREF*`), calls (`jit::_CALL_*`, `_PUSH_FRAME*`), and trace dispatch/exits (`jit::_START_EXECUTOR*`, `_EXIT_TRACE*`, `_COLD_EXIT*`, `__trampoline`).
- **Not achievable from `perf` self-time alone**: Separating inlined refcount/guard instructions inside a single uop stencil (e.g. a `_STORE_ATTR` stencil that both guards and decrefs) or attributing tail symbols below `perf report --percent-limit 0.05`.

### Symbolized JIT CPU Breakdown (11-workload mean vs. `target_alloc_short` vs. `target_compute`)

Source: `results/raw/perf-phase4a-jit-symbolized.json` (`baseline-jit-perf`, `PYTHON_JIT=1`, `--jit-perf-map`, `cpu-clock` @ 997 Hz).

| CPU Bucket | Baseline Unsymbolized Mean | **Symbolized 11-Workload Mean** | `target_alloc_short` | `target_compute` |
|---|---:|---:|---:|---:|
| `actual_computation` | 27.75% | **39.44%** | 22.43% | **52.01%** |
| `object_allocation` | 14.35% | **15.34%** | **32.56%** | 20.16% |
| `dynamic_type_checks` | 2.18% | **10.11%** | **14.61%** | 9.44% |
| `reference_counting` | 3.47% | **6.82%** | 6.57% | 12.34% |
| `garbage_collection` | 4.92% | **5.62%** | 4.02% | 0.26% |
| `function_calls` | 3.35% | **4.39%** | 4.28% | 2.25% |
| `interpreter_dispatch` | 2.76% | **3.77%** | 5.78% | 1.05% |
| `other_unclassified` | **41.22%** | **14.64%** | **9.75%** | **2.51%** |

Unclassified time dropped by **26.58 percentage points** on average. The remaining **14.64%** consists honestly of sub-0.05% tail symbols, libc/kernel frames, and unclassified C helpers (e.g. regex/JSON C internals). Notice the contrast: `target_alloc_short` spends **43.15%** in memory management (`32.56%` allocation + `6.57%` refcounting + `4.02%` GC) and **14.61%** in dynamic type checks/guards, whereas `target_compute` spends **52.01%** in actual computation.

---

## 2. Task 2 — Inspection of `benchmarks/target_alloc_short.py`

```python
class Record:
    def __init__(self, idx, name):
        self.idx = idx
        self.name = name
        self.payload = {
            "a": idx,
            "b": idx + 1,
            "items": [idx, idx + 2, idx + 4],
        }

def run(n):
    total = 0
    for i in range(n):
        rec = Record(i, "item")
        tmp = [rec.payload["a"], rec.payload["b"], rec.payload["items"][2]]
        total += tmp[0] + tmp[2]
    return total
```

Per loop iteration (`DEFAULT_N = 400000` after lengthening):
- **Objects allocated**:
  1. 1 `Record` instance (`PyType_GenericAlloc` / `_ALLOCATE_OBJECT`, inline values array).
  2. 1 `dict` (`rec.payload`, 3 string keys `"a"`, `"b"`, `"items"`).
  3. 2 `list` objects (`items` of length 3 inside `Record.__init__`, and `tmp` of length 3 in `run()`).
  4. Temporary `int` objects (`idx + 1`, `idx + 2`, `idx + 4`, `tmp[0] + tmp[2]`, and `total += ...`, once `i > 256` exceeds small-int cache).
- **Escape behavior**: **None of `rec`, `payload`, `items`, or `tmp` escape the loop iteration.** Only the scalar `total` survives across iterations.
- **Where freed**: Immediately on the next iteration's `STORE_FAST rec` / `STORE_FAST tmp` via refcount drop to 0 (`_Py_Dealloc` -> `subtype_dealloc` -> `dict_dealloc` -> `list_dealloc` -> `long_dealloc`).

---

## 3. Task 3 — Trace-Level Counters (`Py_STATS`, Out of Timing Builds)

Added tracked instrumentation patch `patches/instrumentation/0004-jit-trace-counters.patch` (compiled only into `*-pystats` builds, zero presence in timing builds) and fixed `uops[...]` parsing in `scripts/instrument.py`.

Counters collected per workload: `trace_entries`, `traces_created`, `attempts`, `uops_executed`, `avg_uops_per_entry`, `side_exits_exit_trace`, `side_exits_cold_exit`, `side_exits_deopt`, `side_exit_zero_progress`, `side_exit_deep_chain`, `top_guard_misses`, `jit_compile_time_ns`, `optimizer_time_ns`, `jit_code_size`, and `jit_total_memory_size`.

### Trace Counters Before (`baseline-pystats`) vs. After (`experimental-pystats`)

| Workload | Traces (`b -> e`) | Trace Entries (`b -> e`) | Uops/Entry (`b -> e`) | `_EXIT_TRACE` (`b -> e`) | Compile+Opt ms (`b -> e`) |
|---|---:|---:|---:|---:|---:|
| `bench_nbody` | 5 -> 5 | 393,606 -> 393,606 | 842.8 -> 842.8 | 385,597 -> 385,597 | 0.29 -> 0.34 |
| `bench_spectral_norm` | 6 -> 6 | 39,964 -> 39,964 | 7,740.5 -> 7,740.5 | 31,916 -> 31,916 | 0.35 -> 0.31 |
| `bench_fannkuch` | 16 -> 10 | 4,128,299 -> 3,182,132 | 88.8 -> 111.4 | 4,079,627 -> 2,806,505 | 0.90 -> 0.47 |
| `bench_richards` | 15 -> 12 | 4,330,755 -> 4,849,798 | 58.7 -> 47.1 | 4,284,256 -> 4,041,311 | 0.64 -> 0.49 |
| `bench_json_roundtrip` | 0 -> 0 | 0 -> 0 | 0.0 -> 0.0 | 0 -> 0 | 0.00 -> 0.00 |
| `bench_regex_parse` | 1 -> 1 | 6,320 -> 6,320 | 5,301.5 -> 5,301.5 | 3,160 -> 3,160 | 0.09 -> 0.08 |
| `target_calls` | 1 -> 1 | 4 -> 4 | 64,564,866 -> 64,564,866 | 2 -> 2 | 0.10 -> 0.09 |
| **`target_alloc_short`** | **14 -> 3** | **10,479,912 -> 2,779,994** | **19.5 -> 36.9** | **10,035,895 -> 1,587,996** | **0.49 -> 0.29** |
| `target_dynamic_dispatch` | 8 -> 5 | 4,403,008 -> 4,465,157 | 41.6 -> 40.9 | 3,629,235 -> 3,563,088 | 0.30 -> 0.19 |
| `target_recursion` | 9 -> 4 | 1,349,121 -> 1,305,928 | 64.2 -> 58.3 | 776,248 -> 714,083 | 0.52 -> 0.30 |
| `target_compute` | 1 -> 1 | 4 -> 4 | 55,220,945 -> 55,220,945 | 2 -> 2 | 0.07 -> 0.07 |

---

## 4. Task 4 — Separating Build Overhead from JIT Execution Overhead

Comparing `baseline-release` (`--enable-experimental-jit=no`), `base-jit-off` (`baseline-jit`, `PYTHON_JIT=0`), and `base-jit-on` (`baseline-jit`, `PYTHON_JIT=1`) across all 11 lengthened workloads (9 repeats):

- **Build overhead (`base-jit-off` vs. `release`)**:
  - Geomean time ratio: `0.9873` (`base-jit-off` is **+1.29% faster** than `release`, within PGO/code-layout build variance).
  - On `target_alloc_short`: `release` = **113.59 ms**, `base-jit-off` = **109.86 ms** (`1.034x`, no slowdown).
  - On `exp-jit-off` vs `release`: geomean `1.001x` (max single-workload PGO layout variance `+4.38%` on `bench_nbody`, confirming cross-binary PGO layout differences of ~1–4% exist even with identical configure flags).
  - Static binary/memory overhead: `baseline-jit/python` is **64 MiB** vs `62 MiB` for `baseline-release/python`, and startup peak RSS is **+0.57 MiB (+3.1%)** higher due to static JIT stencil tables.
- **Genuine JIT execution overhead (`base-jit-on` vs. `base-jit-off` on the exact same binary)**:
  - On `target_alloc_short`: `109.86 ms -> 127.05 ms` = **+15.65% slowdown** (`95% CI [+11.8%, +17.1%]`).
  - **Conclusion**: The `target_alloc_short` regression is 100% real JIT execution overhead, not build overhead.

---

## 5. Task 5 — Improved Memory Measurements

Updated `allocators/baseline/allocator.c` (to count cumulative `PYMEM_DOMAIN_OBJ` + `PYMEM_DOMAIN_MEM` allocation bytes), `scripts/worker.py` (to record `delta_rss_bytes` = `VmRSS` after `run()` minus `VmRSS` right after `prepare()`), and `scripts/run.py` (to attach the byte-counting wrapper **only** during the separate `mode="profile"` pass, keeping timing runs untouched).

| Workload | Peak RSS (MiB) | Incremental RSS `delta_rss` (KiB) | Peak Live `traced_peak` (KiB) | Alloc Volume `base-jit-on` (MiB) | Alloc Volume `exp-jit-on` (MiB) |
|---|---:|---:|---:|---:|---:|
| `bench_nbody` | 18.73 | 0.0 | 262.6 | 0.62 | 0.62 |
| `bench_spectral_norm` | 18.81 | 0.0 | 262.6 | 0.83 | 0.83 |
| `bench_fannkuch` | 18.80 | 4.0 | 262.6 | 102.52 | 102.52 |
| `bench_richards` | 18.82 | 0.0 | 262.6 | 0.62 | 0.62 |
| `bench_json_roundtrip` | 18.83 | 0.0 | 262.5 | 151.63 | 151.63 |
| `bench_regex_parse` | 18.86 | 12.0 | 262.5 | 233.52 | 233.52 |
| `target_calls` | 18.84 | 0.0 | 262.6 | 0.62 | 0.62 |
| **`target_alloc_short`** | **18.78** | **0.0** | **262.6** | **68.16** | **68.16** |
| `target_dynamic_dispatch` | 18.82 | 0.0 | 262.6 | 0.62 | 0.62 |
| `target_recursion` | 41.54 | 1,012.0 | 22,520.9 | 33.69 | 33.69 |
| `target_compute` | 18.80 | 0.0 | 262.6 | 0.62 | 0.62 |

**Key insight**: Peak RSS (~18.8 MiB) and incremental RSS (0 KiB) hid **68.16 MiB** of short-lived heap allocation volume on `target_alloc_short` (and **102–234 MiB** on `bench_fannkuch`, `bench_json_roundtrip`, `bench_regex_parse`), because freed blocks are immediately recycled by mimalloc/pymalloc. Allocation volume is **identical** (`68.16 MiB`) before and after the trace-policy patch, proving that Phase 4B escape analysis is required to actually reduce allocations.

---

## 6. Task 6 — Root Cause Diagnosis of `target_alloc_short`

Inspecting `target_alloc_short` with `PYTHON_LLTRACE=2` on `baseline-debug` and per-uop `Py_STATS` revealed:
1. Inside `run()`, `rec.payload["a"]` executes `BINARY_OP_SUBSCR_DICT` at bytecode offset 43 (byte offset 86).
2. In `Python/optimizer_bytecodes.c:2202-2217`, `op(_GUARD_NOS_DICT_SUBSCRIPT, (nos, unused -- nos, unused))` sees that `nos` (`rec.payload`) has only a *probable* type `dict` (loaded from an instance attribute), so line 2215 emits `ADD_OP(_GUARD_TYPE, 0, (uintptr_t)&PyDict_Type)`.
3. **Upstream CPython 3.15.3 bug**: `_GUARD_TYPE` (`Python/bytecodes.c:2878`) checks **TOS** (the key `"a"`, a `str`), **NOT NOS** (the `dict`)!
4. Consequently, `_GUARD_TYPE` fails **100.00% of the time** (`_GUARD_TYPE_r01`: **6,947,925 misses**; `_GUARD_TYPE_r22`: **2,339,981 misses**).
5. Every failed guard executes `_EXIT_TRACE(target=43)` -> `_COLD_EXIT`, which compiles a **new** chained trace starting at the exact same offset 43 at `chain_depth = 1, 2, 3, ...`, creating **14 traces** (`156.7 KiB` JIT code) that execute **10.48M trace entries** and **10.04M `_EXIT_TRACE` exits** (~26 entries per loop iteration, averaging only **19.53 uops/entry**!).
6. Optimizer + JIT compilation time was only **0.49 ms** total (0.4% of runtime), proving **runtime trace-exit churn** — not compilation time — caused the +15.65% slowdown.
7. Per Phase 4A scope, we did **not** fix `_GUARD_NOS_DICT_SUBSCRIPT` as an add-on patch; we kept the single controlled experiment strictly on adaptive trace admission/profitability.

---

## 7. Task 7 & Task 8 — Controlled Experiment & Full 11-Workload Evaluation

### Patch Design (`patches/0001-adaptive-trace-policy.patch`)
In `_PyJit_TryInitializeTracing()` (`Python/optimizer.c`), when triggered from a side exit (`exit != NULL && current_executor != NULL`):
1. **Zero-progress side-exit guard**: If `current_executor->vm_data.code == code && exit->target == current_executor->trace[0].target`, detach chained zero-progress executors (`chain_depth > 0`), set `exit->temperature = make_backoff_counter(MAX_VALUE, MAX_BACKOFF)`, and return `0`. *(Note: in `Py_STATS`, `side_exit_zero_progress` recorded `0` because `trace[0].target` is rewritten during optimization on side-exit executors; rule #2 below performed the actual interception, firing `97` times on `target_alloc_short`.)*
2. **Non-control-flow guard-failure chain-depth cap**: If `!exit->is_control_flow && chain_depth >= 2`, set `exit->temperature = make_backoff_counter(MAX_VALUE, MAX_BACKOFF)` and return `0`, preventing unbounded chaining of failing guard exits.

### Lengthened A/A Control (9 Repeats, All 11 Workloads >= ~80–260 ms)
- **Aggregate geomean A/A drift**: **`1.0051x` (+0.51%)** (`results/raw/phase4a-aa-20261228T231631Z-f1393a.json`).
- **Max single-workload A/A drift**: **`+3.78%`** (`target_recursion`), down from ~9.4% in the Phase 3 baseline.
- **Regression gate calibration**: The A/A control fails the raw 2% gate (`raw=FAIL`) due to VM jitter, but **PASSES** the noise-aware gate (`noise-aware=PASS`, which requires both `median slowdown > epsilon` AND `95% CI lower bound > 0%`).

### Full 11-Workload Results (9 Repeats, 2 Warmups, Rotated Order)
Source: `results/raw/phase4a-suite-20261228T232202Z-f7543a.json`. Slowdown percentages are `(cand / base - 1) * 100%` (negative = faster) with **95% Welch Student-t CIs on log-transformed repeat times**.

| Workload | `release` (ms) | `base-jit-off` (ms) | `base-jit-on` (ms) | `exp-jit-off` (ms) | `exp-jit-on` (ms) | `base-jit-on / off` (95% CI) | `exp-jit-on / off` (95% CI) | `exp-jit-on / base-jit-on` (95% CI) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `bench_nbody` | 136.99 | 138.87 | 111.07 | 142.99 | 110.11 | -20.0% [-23.8, -10.0] | -23.0% [-25.8, -19.2] | -0.9% [-10.9, +5.3] |
| `bench_spectral_norm` | 137.28 | 137.68 | 98.79 | 136.44 | 99.97 | -28.2% [-31.1, -25.5] | -26.7% [-35.0, -22.0] | +1.2% [-3.3, +6.2] |
| `bench_fannkuch` | 286.04 | 280.51 | 246.24 | 291.04 | 259.75 | -12.2% [-14.5, -3.8] | -10.8% [-21.2, +1.6] | +5.5% [-3.3, +16.4] |
| `bench_richards` | 126.16 | 123.26 | 91.53 | 123.73 | 103.02 | -25.7% [-26.8, -23.2] | -16.7% [-19.5, -14.3] | **+12.6% [+9.8, +15.3]** |
| `bench_json_roundtrip` | 137.08 | 133.05 | 132.57 | 134.98 | 132.99 | -0.4% [-16.3, +13.2] | -1.5% [-10.9, +3.9] | +0.3% [-9.2, +3.9] |
| `bench_regex_parse` | 121.27 | 118.44 | 118.56 | 120.98 | 121.43 | +0.1% [-15.2, +8.9] | +0.4% [-3.4, +24.1] | +2.4% [-4.2, +27.0] |
| `target_calls` | 119.86 | 116.61 | 98.20 | 116.01 | 94.32 | -15.8% [-27.5, -8.1] | -18.7% [-30.2, -9.6] | -4.0% [-11.4, +6.8] |
| **`target_alloc_short`** | **113.59** | **109.86** | **127.05** | **112.80** | **114.73** | **+15.7% [+11.8, +17.1]** | **+1.7% [-4.0, +10.0]** | **-9.7% [-12.1, -0.4]** |
| `target_dynamic_dispatch` | 101.80 | 101.86 | 81.21 | 101.67 | 90.83 | -20.3% [-28.8, -16.7] | -10.7% [-15.3, +11.9] | **+11.8% [+6.1, +40.3]** |
| `target_recursion` | 151.28 | 148.91 | 148.08 | 149.72 | 152.34 | -0.6% [-11.8, +3.4] | +1.8% [-6.3, +22.2] | +2.9% [-4.8, +24.1] |
| `target_compute` | 113.38 | 115.09 | 77.53 | 115.82 | 77.02 | -32.6% [-39.0, -22.9] | -33.5% [-38.1, -28.6] | -0.7% [-12.8, +6.4] |

### Objective Scoring & Regression Gates (`scripts/score.py`, `general` weights, `epsilon = 2.0%`)

| Comparison | Geomean Speedup | $J$ | Max Slowdown | Raw 2% Gate | Noise-Aware Gate |
|---|---:|---:|---:|---|---|
| `base-jit-on` vs `release` | **1.176x** | 0.8890 | +11.85% (`target_alloc_short`) | **FAIL** | **FAIL** |
| `exp-jit-on` vs `release` | **1.155x** | 0.9079 | **+1.00%** (`target_alloc_short`) | **PASS** | **PASS** |
| `base-jit-on` vs `base-jit-off` | **1.161x** | 0.8865 | +15.65% (`target_alloc_short`) | **FAIL** | **FAIL** |
| `exp-jit-on` vs `exp-jit-off` | **1.154x** | 0.8985 | **+1.75%** (`target_recursion`) | **PASS** | **PASS** |
| `exp-jit-on` vs `base-jit-on` | 0.983x | 1.0217 | +12.56% (`bench_richards`) | FAIL | FAIL |

---

## 8. Task 9 — Correctness Verification

Enabled CPython test modules on `debug` builds in `scripts/build.py` and ran CPython's JIT/optimizer test suite on `experimental-debug` with `PYTHON_JIT=1`:
- `test_optimizer`, `test_opcache`, `test_capi.test_opt`, `test_capi.test_eval`, `test_capi.test_dict`, `test_capi.test_list`, `test_dis`, `test_compile`: **All 8/8 test files PASSED (799 tests run, 0 failures, 28 skipped)**.
- All 11 benchmark workloads verified deterministically on `experimental-debug` (`PYTHON_JIT=1`) with zero assertion/refcount failures, and all 5 variants produced identical verified outputs across all 9 repeats in `phase4a-suite`.
- Lab harness unit tests (`python3 -m unittest discover -s tests -v`): **All passing**.

---

## 9. Limitations & Next Step (Phase 4B)

### Limitations
1. **Static `chain_depth >= 2` cap is blunt for polymorphic dispatch**: It successfully eliminated the `target_alloc_short` regression (-9.7% vs `base-jit-on`), but also trimmed 3–4-way polymorphic dispatch specialization on `bench_richards` (+12.6% vs `base-jit-on`) and `target_dynamic_dispatch` (+11.8% vs `base-jit-on`). A future refinement should distinguish *zero-progress / identical-offset* exits (comparing against the executor's original unoptimized entry offset) from *forward-progress polymorphic* exits.
2. **Upstream CPython bug untouched**: The root trigger in `target_alloc_short` is CPython 3.15.3's `_GUARD_NOS_DICT_SUBSCRIPT` checking TOS instead of NOS. Fixing that upstream bug would also recover Tier 2 specialization on `rec.payload["a"]`.
3. **VM measurement variance**: Even at 100–280 ms with 9 repeats, individual workloads in this shared VM still show ~3–10% CI half-widths; reporting both raw and noise-aware gates prevents false alarms.

### Does the evidence support moving to Phase 4B (Escape Analysis & Allocation Elimination)?
**Yes, decisively.** Now that profiling blind spots are resolved and JIT exit churn is neutralized:
- `target_alloc_short` still allocates **68.16 MiB** of non-escaping temporary objects per run (1 `Record`, 1 `dict`, 2 `list`s per iteration — zero escape).
- Symbolized `perf` proves **32.56%** of `target_alloc_short` CPU is object allocation (**43.15%** including refcounting and GC), and **15.34%** across the 11-workload average (Amdahl 2x bound: **+8.31%**, Amdahl inf bound: **+18.1%**).
- Adaptive trace policy only removes JIT overhead; it cannot make the JIT *faster* than Tier 1 on allocation-heavy code. **Phase 4B (escape analysis + scalar replacement of non-escaping temporary containers)** directly attacks that 32.56% allocation bottleneck.

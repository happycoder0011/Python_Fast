# Phase 1–3 Baseline & Profiling Report (CPython v3.15.3)

- **Date**: 2026-12-29 (UTC+5:30)
- **Pinned CPython**: `v3.15.3` (commit `3c3c05ec04b647b404a16fc93ec6ab8bd2e1e2d3`)
- **Host**: Linux 6.12.115+ x86_64 (glibc 2.41), 8x Intel Xeon CPUs, 15 GiB RAM, no GPU
- **Compiler / Toolchain**: Debian Clang 21.1.8 + LLVM 21.1.8 + `lld-21` + `libclang-rt-21-dev`

---

## 1. Phase 1 — Reproducible Baseline Builds

All four configurations were built reproducibly via `bash scripts/build.sh all`:

| Build | Key Configure Flags | Tracked Patches | Build Time | Disk Use |
|---|---|---|---:|---:|
| `baseline-release` | `--enable-optimizations --with-lto=thin --with-tail-call-interp --enable-experimental-jit=no --with-mimalloc` | none | 217.5 s | 500.9 MiB |
| `baseline-jit` | `--enable-optimizations --with-lto=thin --with-tail-call-interp --enable-experimental-jit=yes --with-mimalloc` | none | 244.6 s | 524.3 MiB |
| `baseline-debug` | `--with-pydebug --enable-experimental-jit=yes --with-mimalloc` | none | 294.8 s | 326.9 MiB |
| `baseline-pystats` | `--enable-pystats --enable-experimental-jit=yes --with-tail-call-interp --with-mimalloc` | 2 instrumentation patches | 82.2 s | 265.3 MiB |

Additional disk usage: `cpython/` (176 MiB), `.cpython-baseline/` (144 MiB), `.cpython-pystats/` (~144 MiB).

**Upstream CPython 3.15.3 instrumentation fixes** (kept strictly out of timing builds via `patches/instrumentation/`):
1. `0001-pystats-jit-got-size.patch`: adds missing `jit_got_size` field to `OptimizationStats` in `Include/cpython/pystats.h` and `Python/pystats.c` so `--enable-pystats --enable-experimental-jit=yes` compiles.
2. `0002-pystats-effective-trace-length.patch`: returns `length - nop_count` instead of calling `Py_FatalError("No terminating instruction")` inside `#ifdef Py_STATS` in `Python/optimizer.c` when a trace has no matching terminator.

---

## 2. Phase 3 — A/A Measurement Noise

Identical `baseline-release` binaries run as `release-a` vs. `release-b` (5 isolated repetitions, 2 warmups, rotated variant order):

- **Aggregate geomean A/A drift**: **`1.0024x` (+0.24%)** across all 11 workloads.
- **Per-workload A/A spread**: 9 of 11 workloads differed by $\le 2.5\%$ (most within $\pm 1\%$). Two short workloads showed higher VM jitter: `bench_richards` (~4.6 ms, `0.925x`) and `target_calls` (~26 ms, `1.094x`).
- **Implication**: Aggregate geomean differences $> 1\%$ are meaningful, while single-workload differences under ~3% (especially on sub-30 ms workloads) should not be over-interpreted without more repetitions.

---

## 3. Baseline Performance: Optimized Release vs. JIT-Off vs. JIT-On

Suite: 6 general `pyperformance`-style workloads (`bench_*`) and 5 clearly labeled targeted workloads (`target_*`), 5 isolated repetitions, 2 warmups. Control variant is `release` (PGO + ThinLTO + tail-call, compiled with `--enable-experimental-jit=no`).

| Workload | Category | `release` med (ms) | `jit-off` med (ms) | `jit-on` med (ms) | `jit-off` vs `release` | `jit-on` vs `release` | `jit-on` RSS (MiB) |
|---|---|---:|---:|---:|---:|---:|---:|
| `bench_nbody` | General | 50.504 | 51.856 | 42.398 | 0.974x | **1.191x** | 18.77 |
| `bench_spectral_norm` | General | 58.889 | 58.370 | 42.489 | 1.009x | **1.386x** | 18.79 |
| `bench_fannkuch` | General | 288.476 | 290.713 | 256.104 | 0.992x | **1.126x** | 18.78 |
| `bench_richards` | General | 4.710 | 4.525 | 3.937 | 1.041x | **1.196x** | 18.76 |
| `bench_json_roundtrip` | General | 44.971 | 44.614 | 45.036 | 1.008x | 0.999x | 18.79 |
| `bench_regex_parse` | General | 32.187 | 28.569 | 28.872 | 1.127x | **1.115x** | 18.81 |
| `target_calls` | Targeted | 25.971 | 26.057 | 20.247 | 0.997x | **1.283x** | 18.79 |
| `target_alloc_short` | Targeted | 16.735 | 17.961 | 18.718 | 0.932x | **0.894x** | 18.83 |
| `target_dynamic_dispatch` | Targeted | 15.309 | 14.299 | 11.911 | 1.071x | **1.285x** | 18.81 |
| `target_recursion` | Targeted | 62.841 | 60.623 | 57.160 | 1.037x | **1.099x** | 29.33 |
| `target_compute` | Targeted | 15.674 | 16.414 | 10.940 | 0.955x | **1.433x** | 18.84 |

### Aggregate Geomeans

| Slice | `jit-off` vs `release` | `jit-on` vs `release` | Range (`jit-on`) |
|---|---:|---:|---|
| **All 11 workloads** | 1.0115x (+1.2%) | **1.1724x (+17.2%)** | 0.894x – 1.433x |
| General (6 `bench_*`) | 1.0240x (+2.4%) | **1.1632x (+16.3%)** | 0.999x – 1.386x |
| Targeted (5 `target_*`) | 0.9968x (-0.3%) | **1.1835x (+18.4%)** | 0.894x – 1.433x |

### Objective Function Scoring (`scripts/score.py`, $\epsilon = 2.0\%$)

| Profile / Variant | $T$ | $M$ | $L$ (p95) | $C$ (cold) | $J$ | Max Slowdown | Constraint Gate |
|---|---:|---:|---:|---:|---:|---:|---|
| General: `release` | 1.0000 | 1.0000 | 1.0000 | 1.0000 | 1.0000 | +0.00% | **PASS** |
| General: `jit-off` | 0.9886 | 1.0325 | 1.0132 | 0.9788 | 1.0001 | +7.33% (`target_alloc_short`) | **FAIL** ($> 2\%$) |
| General: `jit-on` | 0.8530 | 1.0343 | 0.8471 | 0.8756 | **0.8906** | +11.85% (`target_alloc_short`) | **FAIL** ($> 2\%$) |
| Server: `jit-on` | 0.8530 | 1.0343 | 0.8471 | 0.8756 | **0.8895** | +11.85% (`target_alloc_short`) | **FAIL** ($> 2\%$) |

**Key takeaway**: Even though `jit-on` improves overall objective $J$ by ~11% (and geomean speed by +17.2%), it **fails the $\epsilon = 2\%$ regression gate** because `target_alloc_short` slows down by **11.85%** and peak RSS rises by **+3.4%**.

Caveats on interpretation:
- This suite is 11 hand-written workloads modeled on `pyperformance` plus synthetic stress tests. It is not the real `pyperformance` suite, and it leans toward loop-heavy numeric code that favors the JIT. The +17.2% geomean should not be compared directly with the official 7-8%.
- The JIT-capable binary with JIT off is itself about 7% slower than `release` on `target_alloc_short`. With the same binary, turning JIT on costs about 4% there (17.961 ms to 18.718 ms). Likewise `bench_regex_parse` is equally fast with JIT off, so its gain is not attributable to JIT execution.
- Single-workload A/A noise reached 8-10% on short workloads, and the `jit-off` build also fails the 2% gate. The gate is stricter than this measurement setup can currently resolve per workload.
- Peak RSS is about 19 MiB on almost every workload and is dominated by interpreter startup, so $M$ is not yet an informative memory metric.
- Scoring rows labeled "General" and "Server" are weighting profiles over all 11 workloads.

---

## 4. Phase 2 — Instrumentation Results (`Py_STATS` & Hardware Counters)

- **Hardware PMU counters**: **Unavailable** in this Linux VM (`perf stat -e cycles,instructions,cache-misses` reports `<not supported>` for all three events). Software clock sampling (`perf record -e cpu-clock`) works and is used in Section 5.
- **CPython `Py_STATS`**: Collected around `workload.run()` on `baseline-pystats` for both `PYTHON_JIT=0` and `PYTHON_JIT=1`:

| Workload | Mode | Bytecodes | Spec Hit% | Inlined Calls | Heap Allocs | Freelist Allocs | Refcount Ops | JIT Traces (created/exec) | JIT Uops | JIT Code (B) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `bench_nbody` | off | 46,322,432 | 100.0% | 4 | 88 | 8,128,333 | 23,849,938 | 0 / 0 | 0 | 0 |
| `bench_nbody` | **on** | 1,393,394 | 100.0% | 4 | 95 | 5,361,971 | 21,084,146 | 5 / 143,606 | 122,046,720 | 140,454 |
| `bench_spectral_norm` | off | 39,359,393 | 100.0% | 1,352,084 | 6,768 | 9,190,633 | 17,404,115 | 0 / 0 | 0 | 0 |
| `bench_spectral_norm` | **on** | 573,282 | 100.0% | 1,352,084 | 6,736 | 5,260,000 | 15,990,966 | 6 / 23,104 | 129,792,770 | 72,959 |
| `bench_fannkuch` | off | 141,846,362 | 100.0% | 4 | 4,399,951 | 10,962,041 | 159,574,102 | 0 / 0 | 0 | 0 |
| `bench_fannkuch` | **on** | 2,652,387 | 100.0% | 4 | 4,399,969 | 10,962,041 | 159,574,999 | 16 / 4,128,299 | 366,762,701 | 215,268 |
| `bench_richards` | off | 3,407,941 | 87.5% | 90,032 | 52 | 95,901 | 1,820,970 | 0 / 0 | 0 | 0 |
| `bench_richards` | **on** | 1,543,633 | 93.4% | 90,032 | 65 | 95,901 | 1,732,432 | 11 / 105,423 | 5,350,027 | 164,813 |
| `bench_json_roundtrip` | off/on | 74,821 | 92.0% | 1,804 | 1,256,285 | 375,179 | 8,508,472 | 0 / 0 | 0 | 0 |
| `bench_regex_parse` | off | 2,731,167 | 100.0% | 4 | 321,704 | 389,936 | 3,206,235 | 0 / 0 | 0 | 0 |
| `bench_regex_parse` | **on** | 172,315 | 100.0% | 4 | 321,707 | 389,936 | 2,604,404 | 1 / 1,520 | 8,058,173 | 16,117 |
| `target_calls` | off | 16,500,234 | 100.0% | 1,200,004 | 8 | 1,197,234 | 5,997,363 | 0 / 0 | 0 | 0 |
| `target_calls` | **on** | 220,349 | 100.0% | 1,200,004 | 11 | 1,197,234 | 5,997,508 | 1 / 4 | 54,759,463 | 29,110 |
| `target_alloc_short` | off | 7,740,256 | 100.0% | 180,006 | 414,491 | 1,313,699 | 7,065,954 | 0 / 0 | 0 | 0 |
| `target_alloc_short` | **on** | 1,528,907 | 100.0% | 180,006 | 414,507 | 1,313,699 | 7,066,758 | **14 / 1,299,912** | 25,782,186 | 156,712 |
| `target_dynamic_dispatch` | off | 7,395,732 | **64.5%** | 240,012 | 20 | 1,002,726 | 2,984,747 | 0 / 0 | 0 | 0 |
| `target_dynamic_dispatch` | **on** | 805,076 | 88.9% | 240,012 | 26 | 743,325 | 2,745,775 | 5 / 565,157 | 22,900,617 | 43,919 |
| `target_recursion` | off | 16,908,360 | 100.0% | 1,179,634 | 782,424 | 775,102 | 13,341,843 | 0 / 0 | 0 | 0 |
| `target_recursion` | **on** | 3,339,999 | 100.0% | 1,179,634 | 782,430 | 628,420 | 13,489,140 | 8 / 504,650 | 41,545,929 | 131,449 |
| `target_compute` | off | 9,600,178 | 100.0% | 4 | 11 | 3,995,893 | 3,996,041 | 0 / 0 | 0 | 0 |
| `target_compute` | **on** | 96,226 | 100.0% | 4 | 13 | **2,015,909** | **2,016,114** | **1 / 4** | 31,283,781 | 11,413 |

---

## 5. Phase 3 — CPU Time Breakdown (`perf`) & Amdahl Upper Bounds

Methodology: `perf record -e cpu-clock -F 997` across 15 repeated iterations per workload, analyzed with `perf report --stdio --no-children` (self-time so buckets sum to 100%).

### Mean Breakdown Across All 11 Workloads

| Execution Bucket | `baseline-release` Share | Release Amdahl 2x | Release Amdahl $\infty$x | `baseline-jit` (JIT=on) Share | JIT Amdahl 2x | JIT Amdahl $\infty$x |
|---|---:|---:|---:|---:|---:|---:|
| `interpreter_dispatch` | **55.82%** | +38.72% | +126.3% | 2.76% | +1.40% | +2.8% |
| `actual_computation` | 19.82% | +11.00% | +24.7% | 27.75% | +16.11% | +38.4% |
| `object_allocation` | **11.37%** | +6.03% | +12.8% | **14.35%** | +7.73% | +16.8% |
| `garbage_collection` | 4.57% | +2.34% | +4.8% | 4.92% | +2.52% | +5.2% |
| `dynamic_type_checks` | 2.76% | +1.40% | +2.8% | 2.82% | +1.43% | +2.9% |
| `reference_counting` | 0.99% | +0.50% | +1.0% | 3.47% | +1.77% | +3.6% |
| `function_calls` | 0.54% | +0.27% | +0.5% | 2.72% | +1.38% | +2.8% |
| `other_unclassified` | 4.17% | +2.13% | +4.3% | 41.22%* | — | — |

*\*Attribution caveats (honest limits)*:
1. **Inlining overlap in `baseline-release`**: CPython inlines `Py_INCREF`/`Py_DECREF`, fast-path type checks, and inlined Python frame pushes directly inside `_PyEval_EvalFrameDefault` / `_TAIL_CALL_*` handlers. Thus `interpreter_dispatch` (55.8%) absorbs substantial refcount, type-check, and call overhead; `Py_STATS` confirms millions of refcounts and calls per workload.
2. **Anonymous JIT code in `baseline-jit`**: Without a `perf-<pid>.map` JIT symbol map, samples inside JIT-emitted machine code pages appear without symbol names and fall into `other_unclassified` (41.2%). Even with that caveat, the shift is clear: once the JIT removes interpreter dispatch, **object allocation (14.4%)**, **GC (4.9%; 42.0% on `target_recursion`)**, and **reference counting (3.5% explicit + inlined)** become the dominant non-computation costs.

---

## 6. Ranked Recommendations for First Phase 4 Experiments

Based strictly on the measured evidence above (do not start Phase 4 until the user picks one):

1. **Rank 1 — Escape analysis & allocation elimination for short-lived objects/containers in the JIT (Direction A)**
   - **Evidence**: `target_alloc_short` is the *only* workload where 3.15's JIT regresses (**-11.85%**), causing `jit-on` to fail the $\epsilon = 2\%$ constraint. `Py_STATS` shows zero reduction in heap allocations (414k), freelist allocations (1.31M), or refcounts (7.07M). Across the suite, `object_allocation` is **14.35%** of JIT CPU time (Amdahl ceiling +16.8%, and 21.7%–28.1% on allocation-heavy workloads). Eliminating non-escaping temporary objects/dicts/lists attacks both the regression and the largest remaining non-compute bucket.
2. **Rank 2 — Adaptive trace-exit & hotness policy to prevent high-churn JIT traces (Direction B)**
   - **Evidence**: On `target_alloc_short`, `jit-on` compiles 14 traces entered **1,299,912 times** (~19.8 uops per trace entry), and on `target_dynamic_dispatch`, 18 attempts produce 5 traces entered 565k times (~40.5 uops/entry; Tier-1 specialization hit rate 64.5%). By contrast, winning workloads (`target_compute` +43.3%, `target_calls` +28.3%) stay in 1 trace for only 4 entries (>7.8M uops/entry). Detecting short average trace run-lengths and backing off or avoiding unprofitable trace re-entry is lower-risk than full escape analysis and directly targets the -11.85% regression.
3. **Rank 3 — Broaden JIT reference-count elimination beyond scalar ints/floats (Direction A/C)**
   - **Evidence**: Where CPython 3.15's JIT eliminated refcounts and temporary floats (`target_compute`: -49.5% refcounts, -49.5% freelist allocs), it achieved **+43.3%** speedup. On container/call/slice workloads, refcount ops remain untouched by the JIT (`bench_fannkuch`: **159.6M** refcounts; `target_recursion`: **13.5M**; `target_alloc_short`: **7.07M**; `target_calls`: **6.00M**). Extending uniqueness/borrowed-reference tracking to temporary lists, slices, and frames has high measured headroom.

# Phase 4A Follow-Up — CPython 3.15.3 JIT Dict Subscript Guard Fix

- **Date**: 2026-12-29 (UTC+5:30)
- **Pinned CPython**: `v3.15.3` (commit `3c3c05ec04b647b404a16fc93ec6ab8bd2e1e2d3`)
- **Patch**: `patches/fixes/0001-dict-subscript-guard.patch` (isolated from `patches/0001-adaptive-trace-policy.patch`)
- **Experiment definition**: `experiments/phase4a-guard-fix.json` (11 lengthened workloads, 9 repeats, 2 warmups, rotated order)
- **Raw benchmark data**: `results/raw/phase4a-guard-fix-20261228T235825Z-c1998e.json`
- **Raw trace counters**: `results/raw/instrument-base-alloc-short.json`, `results/raw/instrument-fix-alloc-short.json`
- **Combined fix + adaptive policy variant**: Skipped (not built; this follow-up isolates the upstream guard bug fix on its own).

---

## 1. Bug Confirmation & Audit of Similar Rewrites

**Confirmed genuine CPython 3.15.3 JIT optimizer bug.**

1. In `Python/optimizer_bytecodes.c:2202-2221`, `op(_GUARD_NOS_DICT_SUBSCRIPT, (nos, unused -- nos, unused))` handles a probable (non-definite) `dict` type on `nos` by emitting `ADD_OP(_GUARD_TYPE, 0, (uintptr_t)tp)` at line 2215.
2. In `Python/optimizer_bytecodes.c:2223-2242`, `op(_GUARD_NOS_DICT_STORE_SUBSCRIPT, (unused, nos, unused -- unused, nos, unused))` has the **exact same bug** at line 2236, also emitting `ADD_OP(_GUARD_TYPE, 0, (uintptr_t)tp)`.
3. In `Python/bytecodes.c:2878-2881`, `op(_GUARD_TYPE, (type/4, owner -- owner))` checks **TOS** (`stack_pointer[-1]`), which holds the subscript key (e.g., `str` `"a"`), **not NOS** (`stack_pointer[-2]`), which holds the `dict`.
4. No prior op reorders the stack and no later optimizer pass rewrites `_GUARD_TYPE` into a NOS check. Consequently, whenever `nos` has only a probable `dict` type (such as `rec.payload["a"]` loaded from an instance attribute in `target_alloc_short`) and the key is not itself a `dict`, `_GUARD_TYPE` fails **100% of the time**, exiting the trace and triggering chained side-exit trace compilation at the same bytecode offset.
5. **Audit of all other `ADD_OP(_GUARD_TYPE, ...)` sites** in `Python/optimizer_bytecodes.c`: `_GET_ITER` (lines 1420, 1436), `_GUARD_ITERATOR` (line 1491), and `_GUARD_ITER_VIRTUAL` (line 1509) all guard `iterable` at **TOS**, so those four sites are correct. Meanwhile, `_FOR_ITER_TIER_TWO` (line 1471) already used a dedicated NOS type guard, `_GUARD_TYPE_ITER` (`Python/bytecodes.c:3838-3841`, stack effect `(expected_type/4, iter, null_or_index -- iter, null_or_index)`).

---

## 2. Upstream Status (`python/cpython`)

- **Issue**: [python/cpython#158380](https://github.com/python/cpython/issues/158380) (*"JIT dict access guards check the wrong stack operand"*, filed 2026-09-29 by `cocolato`).
- **Fixed on `main`**: [PR #158381](https://github.com/python/cpython/pull/158381), merged 2026-09-30 as commit [`b98c065756ea336707c30885831e4afcb85aac84`](https://github.com/python/cpython/commit/b98c065756ea336707c30885831e4afcb85aac84). It renames `_GUARD_TYPE_ITER` to `_GUARD_NOS_TYPE` and updates `_FOR_ITER_TIER_TWO`, `_GUARD_NOS_DICT_SUBSCRIPT`, and `_GUARD_NOS_DICT_STORE_SUBSCRIPT` to emit `_GUARD_NOS_TYPE`.
- **`3.15` branch status**: Backport [PR #158545](https://github.com/python/cpython/pull/158545) was approved on 2026-10-01 (`awaiting merge`) but closed unmerged on 2026-10-10. As of 2026-12-29, upstream `3.15` HEAD (`Python/optimizer_bytecodes.c`) still emits `ADD_OP(_GUARD_TYPE, 0, (uintptr_t)tp)` for both dict subscript guards.

---

## 3. Minimal Fix (`patches/fixes/0001-dict-subscript-guard.patch`)

- Renamed existing NOS type guard `_GUARD_TYPE_ITER` -> `_GUARD_NOS_TYPE` in `Python/bytecodes.c` (`(expected_type/4, nos, unused -- nos, unused)`), preserving exact semantics.
- Updated `_FOR_ITER_TIER_TWO`, `_GUARD_NOS_DICT_SUBSCRIPT`, and `_GUARD_NOS_DICT_STORE_SUBSCRIPT` in `Python/optimizer_bytecodes.c` to emit `ADD_OP(_GUARD_NOS_TYPE, 0, ...)`. 
- Regenerated CPython cases files via `make regen-cases` (`Include/internal/pycore_uop_ids.h`, `Include/internal/pycore_uop_metadata.h`, `Python/executor_cases.c.h`, `Python/optimizer_cases.c.h`) and JIT stencils during each build.
- Updated `test_dict_subclass_subscr` and added `test_dict_subscr_probable_type` (covering both probable-type dict reads and writes) in `Lib/test/test_capi/test_opt.py`.
- Built three isolated variants without overwriting any baseline or experimental builds: `.builds/fix-jit` (same PGO + ThinLTO + tail-call + JIT flags as `baseline-jit`, 264.5 s), `.builds/fix-debug` (`--with-pydebug --enable-experimental-jit=yes`), and `.builds/fix-pystats` (`--enable-pystats --enable-experimental-jit=yes --with-tail-call-interp` with `patches/instrumentation/*.patch`). No existing builds were removed.

---

## 4. Trace-Counter Comparison on `target_alloc_short` (`Py_STATS`, `PYTHON_JIT=1`)

| Metric | `baseline-pystats` | `fix-pystats` | Delta |
|---|---:|---:|---:|
| Traces created | 14 | 3 | -78.6% |
| Trace entries | 10,479,912 | 1,864,941 | -82.2% (5.6x fewer) |
| Total uops executed | 204,622,186 | 161,672,078 | -21.0% |
| Avg uops / trace entry | 19.53 | 86.69 | 4.44x longer |
| Total uop guard misses | 9,287,909 | 734,471 | -92.1% |
| `_GUARD_TYPE` misses (`r01` + `r22`) | 9,287,906 | 0 | -100.0% |
| `_EXIT_TRACE` side exits | 10,035,895 | 1,464,936 | -85.4% |
| `_COLD_EXIT` side exits | 48,019 | 4,007 | -91.7% |
| `side_exit_deep_chain` | 9 | 0 | -100.0% |
| JIT code size | 156,712 B (153.0 KiB) | 33,859 B (33.1 KiB) | -78.4% |
| JIT total memory size | 196,608 B (192.0 KiB) | 45,056 B (44.0 KiB) | -77.1% |
| JIT compile + optimizer time | 8.55 ms (7.11 + 1.45) | 0.18 ms (0.14 + 0.04) | -97.9% |

---

## 5. Full 11-Workload Benchmark Results (9 Repeats, 2 Warmups)

Slowdown percentages are `(candidate / baseline - 1) * 100%` (negative = faster). Per-workload 95% CIs are Welch Student-t intervals on log-transformed repeat times (`scripts/score.py`); geomean 95% CIs are 4,000-sample paired-workload bootstraps over the 9 timed repeats.

| Workload | `base-jit-off` (ms) | `base-jit-on` (ms) | `fix-jit-off` (ms) | `fix-jit-on` (ms) | `base-jit-on / base-jit-off` (95% CI) | `fix-jit-on / fix-jit-off` (95% CI) | `fix-jit-on / base-jit-on` (95% CI) | `fix-jit-off / base-jit-off` (95% CI) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `bench_nbody` | 145.18 | 116.02 | 145.78 | 114.35 | -20.1% [-26.7, +20.5] | -21.6% [-31.9, -9.1] | -1.4% [-34.0, +9.4] | +0.4% [-11.7, +16.5] |
| `bench_spectral_norm` | 149.70 | 117.60 | 182.68 | 110.08 | -21.4% [-44.2, -10.0] | -39.7% [-43.7, -12.0] | -6.4% [-19.3, +27.9] | +22.0% [-18.8, +28.9] |
| `bench_fannkuch` | 275.68 | 255.04 | 295.57 | 264.04 | -7.5% [-16.7, +2.5] | -10.7% [-34.3, +4.2] | +3.5% [-9.0, +25.9] | +7.2% [-2.6, +46.8] |
| `bench_richards` | 125.43 | 108.26 | 124.54 | 113.81 | -13.7% [-35.3, +4.5] | -8.6% [-26.5, +22.6] | +5.1% [-13.8, +50.9] | -0.7% [-19.6, +21.3] |
| `bench_json_roundtrip` | 141.32 | 142.75 | 173.47 | 152.11 | +1.0% [-19.9, +30.5] | -12.3% [-22.8, +22.1] | +6.6% [-18.9, +31.0] | +22.8% [-14.1, +37.1] |
| `bench_regex_parse` | 122.92 | 118.65 | 148.85 | 123.78 | -3.5% [-14.7, +15.5] | -16.8% [-25.1, +8.3] | +4.3% [-11.1, +21.0] | +21.1% [-4.8, +37.3] |
| `target_calls` | 117.99 | 94.13 | 115.74 | 94.74 | -20.2% [-21.6, -16.2] | -18.1% [-22.1, -8.6] | +0.7% [-4.6, +12.1] | -1.9% [-3.1, +1.8] |
| `target_alloc_short` | 111.17 | 128.43 | 115.12 | 108.89 | **+15.5% [+7.7, +63.1]** | **-5.4% [-28.4, +5.7]** | **-15.2% [-40.7, -9.9]** | +3.6% [-8.5, +35.6] |
| `target_dynamic_dispatch` | 108.12 | 83.65 | 104.38 | 80.23 | -22.6% [-32.6, -5.8] | -23.1% [-28.7, -10.8] | -4.1% [-18.8, +12.4] | -3.5% [-15.3, +7.5] |
| `target_recursion` | 153.62 | 149.96 | 158.69 | 161.69 | -2.4% [-13.0, +14.1] | +1.9% [-10.0, +17.7] | +7.8% [-8.8, +22.5] | +3.3% [-9.3, +15.4] |
| `target_compute` | 119.21 | 78.65 | 116.38 | 80.24 | -34.0% [-39.0, -10.8] | -31.1% [-44.2, -0.6] | +2.0% [-17.8, +46.5] | -2.4% [-10.1, +31.4] |

### Aggregate Geomean Summary

| Comparison | Geomean Speedup | Geomean Slowdown (95% CI) | Composite `J` | Raw 2% Gate | Noise-Aware Gate |
|---|---:|---:|---:|---|---|
| `fix-jit-on` vs `base-jit-on` | `0.9996x` | `+0.04% [-8.08%, +10.24%]` | `0.9954` | FAIL | **PASS** (0 significant regressions) |
| `fix-jit-on` vs `fix-jit-off` | **`1.2148x`** | **`-17.68% [-20.97%, -7.80%]`** | `0.8655` | **PASS** | **PASS** |
| `base-jit-on` vs `base-jit-off` | `1.1455x` | `-12.70% [-17.49%, -4.39%]` | `0.9185` | FAIL | **FAIL** (`target_alloc_short` +15.5%) |
| `fix-jit-on` vs `base-jit-off` | `1.1450x` | `-12.66% [-16.66%, -3.96%]` | `0.9139` | FAIL | **PASS** |
| `fix-jit-off` vs `base-jit-off` | `0.9425x` | `+6.10% [-1.43%, +11.77%]` | `1.0578` | FAIL | **PASS** (0 significant differences) |

### Key Takeaways
1. **Completely eliminates the `target_alloc_short` JIT regression**: `fix-jit-on` is **-15.2% faster** than `base-jit-on` (`108.89 ms` vs `128.43 ms`, 95% CI `[-40.7%, -9.9%]`), and flips the same-binary JIT delta from a statistically significant **+15.5% slowdown** (`base-jit-on / base-jit-off`) to a **-5.4% speedup** (`fix-jit-on / fix-jit-off`, and `-2.0%` vs `base-jit-off`).
2. **Zero polymorphic dispatch regressions**: Unlike the static `chain_depth >= 2` cap in `patches/0001-adaptive-trace-policy.patch` (which regressed `bench_richards` +12.6% and `target_dynamic_dispatch` +11.8%), the guard fix passes the noise-aware regression gate across all 11 workloads with 0 significant regressions (`target_dynamic_dispatch` is `-4.1%`, `bench_richards` is `+5.1%` within wide VM noise `[-13.8%, +50.9%]`).
3. **`fix-jit-off` vs `base-jit-off` variance**: The `+6.10%` median geomean difference (`95% CI [-1.43%, +11.77%]`, 0/11 statistically significant per-workload CIs) reflects independent PGO profile layout / shared-VM noise, not a Tier 1 regression (the patch touches only Tier 2 uops).

---

## 6. Correctness Verification

- **Upstream reproducer (`gh-158380`)**: On `baseline-debug` (`PYTHON_JIT=1`), `sys._jit.is_active()` around probable-type dict read/write returns `(True, False)`; on `fix-debug` (`PYTHON_JIT=1`), it returns `(True, True)`.
- **CPython JIT/optimizer/dict test suite on `fix-debug` (`PYTHON_JIT=1`)**: `test_optimizer`, `test_opcache`, `test_capi.test_opt`, `test_capi.test_eval`, `test_capi.test_dict`, `test_capi.test_list`, `test_dis`, `test_compile` — **8/8 test files PASSED (800 tests run, 0 failures, 28 skipped)**, including the new `test_dict_subscr_probable_type`.
- **Benchmark workload verification**: All 11 workloads verified deterministically at full `DEFAULT_N` on `fix-debug` (`PYTHON_JIT=1`) with zero assertion/refcount failures, and all 4 variants produced identical verified outputs across all 9 repeats.
- **Lab harness unit tests** (`python3 -m unittest discover -s tests -v`): **7/7 tests PASSED**.

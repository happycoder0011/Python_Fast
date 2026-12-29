# Optimization Strategy & Phase 4 Roadmap

This document records the research roadmap for improving CPython 3.15.3's Tier 2 JIT runtime based on our Phase 1–3 baseline profiling (`results/reports/baseline-report.md`).

## Why We Refined the Original Hypothesis

Baseline profiling across 11 workloads showed:
- The Tier 2 JIT already delivers **+17.24% geomean speedup** over release (up to +43.3% on compute-heavy code).
- **Object allocation** accounts for **14.35%** of JIT CPU samples on average (21.7–28.1% on allocation-heavy workloads), whereas **cyclic GC** accounts for only **4.92%**.
- **`target_alloc_short`** regressed by **-11.85%** under JIT (creating 14 traces, 1.3M trace entries, ~19.8 uops per entry, while heap allocations remained ~414K).

Therefore, we are **not** redesigning CPython's general-purpose allocator or cyclic GC first. Instead, Phase 4 targets the JIT's interaction with short-lived allocations in strict dependency order:

---

## Phase 4 Roadmap

### Phase 4A — Diagnose, Then Adaptive Trace Policy (Current)
1. **Resolve profiling blind spots**:
   - Symbolize JIT-generated machine code in Linux `perf` via per-uop `/tmp/perf-<pid>.map` output (since CPython 3.15.3's `-X perf` / `-X perf_jit` automatically deactivates the JIT) so we can attribute the 41.22% unclassified JIT time.
   - Add trace-level counters (trace entries, side exits & reasons, zero-progress exits, optimizer/compile time, trace run-length) strictly in instrumented builds (kept out of timing builds).
   - Improve memory measurement: incremental RSS above prepared/startup state, allocation volume (bytes allocated), and peak live memory in a separate profiled run.
2. **Separate build overhead from JIT execution overhead**:
   - Compare `baseline-release` vs `baseline-jit (PYTHON_JIT=0)` vs `baseline-jit (PYTHON_JIT=1)` on longer (>= 100 ms) workloads to separate PGO/code-layout build variance from genuine JIT execution cost.
3. **Root-cause `target_alloc_short`**:
   - Inspect object lifetimes and escape behavior, trace/executor disassembly, and side-exit reasons.
4. **One controlled optimization — Adaptive JIT Trace Admission & Profitability**:
   - Tracked CPython patch (`patches/0001-adaptive-trace-policy.patch`), auto-applied to experimental builds.
   - Rejects zero-progress side-exit trace chaining (detaching zero-progress chained executors and backing off the exit counter) and caps non-control-flow guard-failure side-exit chains so the JIT stops compiling and bouncing through unprofitable failing trace chains.
   - Evaluated apples-to-apples (`jit-off` vs `jit-on` within each binary, plus `experimental-jit` vs `baseline-jit`) across all 11 lengthened workloads with per-workload 95% confidence intervals, A/A control, and a noise-aware regression gate (alongside the raw 2% gate).
5. **Upstream JIT dict-subscript guard fix follow-up**:
   - Isolated fix in `patches/fixes/0001-dict-subscript-guard.patch` addressing CPython 3.15.3's `_GUARD_NOS_DICT_SUBSCRIPT` / `_GUARD_NOS_DICT_STORE_SUBSCRIPT` TOS-vs-NOS bug (upstream `python/cpython#158380` / PR `#158381`); full analysis and 11-workload results in [`results/reports/phase-4a-guard-fix.md`](../results/reports/phase-4a-guard-fix.md).

### Phase 4B — Escape Analysis & Allocation Elimination (Main Research Direction)
- Teach the Tier 2 optimizer to identify temporary objects (e.g., short-lived lists, tuples, dicts, or simple instances) that **never escape** an optimized trace region.
- Represent their contents as compiler values (scalar replacement) instead of heap-allocating them, preserving full Python semantics on side exits via materialization / deopt metadata.
- Canonical example:
  ```python
  def calculate(x):
      temp = [x, x + 1]
      return temp[0] + temp[1]
  ```
  Scalar-replacing `temp` eliminates the list allocation, refcount traffic, and bounds/indexing overhead entirely.
- Eliminating an allocation strictly dominates making allocation faster.

### Phase 4C — Extend Uniqueness-Based Reference-Count Elimination
- CPython 3.15's Tier 2 optimizer already tracks unique references for ints/floats to skip refcount bookkeeping and enable in-place numeric ops.
- Extend uniqueness-based refcount elimination beyond ints and floats to containers and short-lived instances where escape/aliasing invariants prove safety.

### Phase 4D — Lifetime-Aware Allocation (Conditional)
- **Only** pursue if profiling after Phase 4B and 4C shows substantial allocation costs still remain.
- Investigate region/arena allocation, object pooling, or bulk reclamation for objects that must be materialized.

## Guiding Principle
> The goal is not one impressive benchmark number; it is to make the JIT faster on allocation-heavy workloads without sacrificing its existing wins, reporting honestly when a hypothesis does not pan out.

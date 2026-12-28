# CPython Optimization Strategy

## 1. Goal

Build the fastest practical CPython across a distribution of real workloads without breaking Python semantics. Every experiment is evaluated against the **fully optimized existing CPython 3.15 build** (PGO + ThinLTO + tail-calling interpreter, both with and without the experimental JIT)—never against an artificially slow baseline.

## 2. Objective Function and Constraints

We model runtime optimization as a constrained multi-objective problem:

$$\min\; J = w_1 T + w_2 M + w_3 L + w_4 C$$

where each term is normalized relative to the control baseline (so the baseline has $T = M = L = C = 1.0$):

- **$T$**: geometric-mean execution time across the workload suite.
- **$M$**: geometric-mean peak memory consumption (process peak RSS).
- **$L$**: geometric-mean tail latency (p95 execution time across isolated runs).
- **$C$**: compilation / warmup overhead (cold first-run time vs. steady-state, plus JIT code memory when applicable).
- **$w_i$**: non-negative weights ($\sum w_i = 1$) adjusted by target profile (general-purpose, server/latency-sensitive, or data-processing).

Hard constraints (any violation rejects a candidate):

1. **Correctness = 100%**: every workload checksum and test suite passes on both release and `--with-pydebug` builds.
2. **Memory leaks = 0**: no unbounded RSS growth across repeated invocations.
3. **Semantic regressions = 0**: observable Python behavior (exceptions, finalizers, weakrefs, C API contracts) is preserved.
4. **Worst-case slowdown $\le \epsilon$**: no individual workload regresses by more than $\epsilon$ (default $\epsilon = 2\%$).

## 3. Methodology

Compiler and runtime passes interact nonlinearly (for example, inlining exposes constant propagation, which can eliminate allocations and reference counts, while increasing register pressure or code size). We therefore combine four practices:

1. **Constrained multi-objective scoring** (`scripts/score.py`) instead of optimizing a single microbenchmark.
2. **Amdahl's law before implementation**: profile first and compute the theoretical speedup ceiling $S = \frac{1}{(1 - f) + f / k}$ for each execution-time bucket before writing an optimization.
3. **Design of experiments**: measure A/A noise first, isolate one change at a time, and test on repeated isolated processes with rotated variant order.
4. **Portfolio / pass-combination search**: evaluate combinations of individually promising passes to find net-positive portfolios under the constraints.

## 4. Project Targets (Goals, Not Forecasts)

| Metric | Target |
|---|---|
| General benchmark suite (geomean) | 5–10% faster |
| Selected bottleneck-heavy workloads | 20–30% faster |
| Peak memory on targeted workloads | 15–25% lower |
| Worst-case regression on general workloads | Ideally < 2% |

## 5. Candidate Optimization Priorities (Pre-Measurement Judgments)

Ranked before profiling our local suite; actual implementation order is governed by Phase 3 profiling evidence:

1. **Cross-bytecode JIT optimization** (very high potential / very high difficulty)
2. **Escape analysis + allocation elimination** (very high / very high)
3. **Reference-count elimination** (high / high)
4. **Register allocation and stack-traffic reduction** (high / high)
5. **Function-call and frame optimization** (high / high)
6. **Adaptive specialization policy** (high / medium–high)
7. **Object layout and cache locality** (medium–high / high)
8. **Allocator redesign** (workload-dependent / medium–high)
9. **Cyclic GC improvements** (workload-dependent / high)
10. **Compiler frontend simplification** (usually smaller runtime impact / medium)

## 6. Top Three Research Directions

- **Direction A — Whole-region optimization with lifetime analysis** (primary hypothesis): optimize across multi-bytecode regions, infer object lifetimes/escapes, eliminate temporary allocations, and remove unnecessary reference-count traffic simultaneously.
- **Direction B — Adaptive optimizer policy**: improve hot-code detection, specialization thresholds, unstable-site detection, and JIT compilation/deoptimization decisions so optimization effort is spent where it pays back.
- **Direction C — Object representation and memory-traffic elimination**: reduce object overhead and indirection via scalar replacement, compact representations, and better locality.

## 7. Five-Phase Roadmap

1. **Phase 1 — Baseline**: pin the latest stable CPython 3.15 release (`v3.15.3`) and reproducibly build fully optimized standard, JIT-enabled, JIT-disabled, debug, and instrumentation (`--enable-pystats`) interpreters.
2. **Phase 2 — Instrumentation**: automate collection of bytecode frequencies, specialization hit/miss, JIT compilation/deopt counts, function calls, allocations/deallocations, refcount operations, and hardware counters (where supported by the host).
3. **Phase 3 — Profiling**: run a representative benchmark suite, quantify A/A noise, measure JIT vs. optimized interpreter, break down CPU time into execution buckets with a sampling profiler, and compute Amdahl upper bounds.
4. **Phase 4 — Single-pass and combination experiments**: implement one hypothesis at a time and test interactions. *(Not started yet.)*
5. **Phase 5 — Portfolio selection**: keep only the combination that improves $J$ while satisfying all constraints.

---

## 8. Verification of Claims Against Primary Sources

Before starting Phase 1, we checked key statements from the initial strategy notes against CPython `v3.15.3` source code, the official Python 3.15 documentation (`docs.python.org/3.15/whatsnew/3.15.html`), and `peps.python.org/pep-0836/`.

### 8.1 Optimization status in CPython 3.15.3

- **Implemented in standard (non-JIT) CPython 3.15**: constant folding, CFG/peephole optimization, PEP 659 adaptive specialization, inline caching, superinstructions, and the optional tail-calling interpreter (`--with-tail-call-interp`, supported by Clang 19+). `mimalloc` is also the default raw-memory allocator on free-threaded builds.
- **Shipped specifically inside the experimental JIT (`--enable-experimental-jit=yes`), not the default interpreter**:
  - *Basic register allocation* (`gh-135379`)
  - *Expanded constant propagation* (`gh-132732`)
  - *Reference-count elimination where safe* (`gh-134584`)
  - *Unique-reference tracking enabling refcount elimination and in-place int/float operations* (`gh-143414`, `gh-146306`)
  - *Overhauled trace-recording frontend* (`gh-139109`), *LLVM 21 stencil generation* (`gh-140973`), and *GDB / `backtrace()` unwind support*.
- **Correction**: Labeling register allocation, constant propagation, refcount elimination, and in-place numerics simply as "improving" in CPython obscures an important boundary: in 3.15.3 they are **active only in the experimental JIT tier**, which is still off by default in standard builds.

### 8.2 Official Python 3.15 JIT benchmark figures

- `docs.python.org/3.15/whatsnew/3.15.html` reports:
  - **7–8% geometric mean** speedup on `pyperformance` over the standard CPython interpreter built with all optimizations enabled on **x86-64 Linux**.
  - **11–12% geometric mean** speedup over the tail-calling interpreter with all optimizations enabled on **AArch64 macOS**.
  - Per-benchmark range from roughly **15% slowdown to over 100% speedup**, with the explicit caveat **"(ignoring the `unpack_sequence` microbenchmark)"**.
- The PEP 836 Appendix (measured 2026-06-16 to 2026-06-27 across four Tier-1 machines) reports **4.7%–12.6%** geometric mean speedup: `1.069x` on x86-64 Linux (`ripley`), `1.073x` on AArch64 Linux (`sulaco`), `1.126x` on M3 Pro macOS (`jones`, JIT+tailcall), and `1.047x` on x86-64 Windows (`prometheus`, JIT+tailcall).

### 8.3 What PEP 836 actually proposes (and its status)

- **Claim in initial notes**: PEP 836 (*JIT Go Brrr*) "discusses a more traditional control-flow-based optimizer and local rewrites as an evolution of CPython's JIT architecture."
- **Correction from primary source (`peps.python.org/pep-0836/`)**:
  1. **Status**: PEP 836 (*JIT Go Brrr: The Path to a Supported JIT Compiler for CPython*, created 2026-07-02, targeting 3.16) is **Withdrawn** (resolution date: **2026-10-19**).
  2. **Actual proposal**: It proposed a 2.5-year governance and milestone roadmap for promoting the JIT to supported status—with a minimum performance bar of **$\ge 20\%$ geometric mean speedup** on `pyperformance` for the JIT + free-threaded build vs. the non-JIT free-threaded build by Python 3.17b1.
  3. **Architectural change**: In Year 1 it proposed evolving **only the frontend** from trace recording to a **method-based** frontend, explicitly keeping the IR, middle-end optimizer, and Copy-and-Patch backend almost unchanged from CPython 3.15, alongside free-threading compatibility, native/Python profiler & debugger support, and a reproducible distribution story.

## 9. Phase 4 Roadmap

See [phase-4-roadmap.md](phase-4-roadmap.md) for the refined Phase 4 plan and [../results/reports/phase-4a-report.md](../results/reports/phase-4a-report.md) for the Phase 4A results.

# Python Runtime Lab

A reproducible CPython optimization laboratory for measuring, instrumenting, profiling, and experimenting on CPython internals while preserving Python semantics. Every candidate change is evaluated against the **fully optimized existing CPython 3.15 build** (PGO + ThinLTO + tail-calling interpreter, with and without the experimental JIT).

See [docs/optimization-strategy.md](docs/optimization-strategy.md) for the objective function, constraints, methodology, and primary-source verification, and [results/reports/baseline-report.md](results/reports/baseline-report.md) for the Phase 1–3 measured baseline and profiling findings.


Phase 4A diagnosis and the adaptive trace-policy experiment are described in [docs/phase-4-roadmap.md](docs/phase-4-roadmap.md) and [results/reports/phase-4a-report.md](results/reports/phase-4a-report.md).

## Setup

Requirements: Git, Clang 21 + LLVM 21 (for tail-call interpreter and JIT stencil generation), `make`, `pkg-config`, and Python 3.9+ to run the harness scripts. The harness itself uses only the Python standard library. No GPU is needed.

**macOS (Apple Silicon / Intel)**

```bash
xcode-select --install
brew install llvm@21 openssl@3 libffi sqlite xz pkg-config
```

**Debian / Ubuntu (Linux)**

```bash
# Install LLVM 21 + Clang 21 + lld-21 + PGO runtime (e.g. via apt.llvm.org)
sudo apt-get install build-essential pkg-config zlib1g-dev libffi-dev \
  libbz2-dev liblzma-dev libsqlite3-dev libssl-dev \
  clang-21 llvm-21 lld-21 libclang-rt-21-dev linux-perf
```

**Build CPython 3.15.3 baseline configurations**

```bash
bash scripts/build.sh all
```

This fetches the pinned CPython release (`cpython.version`, `v3.15.3`) into `./cpython` and builds four out-of-tree configurations under `.builds/` (measured on 8-core x86-64 Linux):

- `baseline-release`: PGO + ThinLTO + tail-call interpreter, `--enable-experimental-jit=no` (~3.6 min, ~501 MiB).
- `baseline-jit`: identical PGO + ThinLTO + tail-call flags, `--enable-experimental-jit=yes` (~4.1 min, ~524 MiB). Supports both `PYTHON_JIT=1` and `PYTHON_JIT=0`.
- `baseline-debug`: `--with-pydebug --enable-experimental-jit=yes` (~4.9 min, ~327 MiB) for correctness checks.
- `baseline-pystats`: `--enable-pystats --enable-experimental-jit=yes` (~1.4 min, ~265 MiB) built from a separate `.cpython-pystats` worktree with tracked instrumentation patches in `patches/instrumentation/` so timing builds stay untouched.

To save disk space on macOS or smaller machines, build individual modes such as `bash scripts/build.sh release jit`. Set `JOBS=4` to limit parallel jobs.

## Run

```bash
# Smoke checks & unit tests
bash scripts/benchmark.sh smoke
bash scripts/benchmark.sh smoke-debug
python3 -m unittest discover -s tests -v

# Phase 3 baseline suite & A/A noise check
bash scripts/benchmark.sh aa-noise
bash scripts/benchmark.sh baseline-suite

# Objective function scoring (J = w1*T + w2*M + w3*L + w4*C)
python3 scripts/score.py results/raw/baseline-suite-*.json --weights general --epsilon 0.02

# Phase 2 instrumentation (Py_STATS + hardware PMU probe)
python3 scripts/instrument.py bench_nbody target_alloc_short --jit both

# Phase 3 sampling profiler (perf cpu-clock breakdown + Amdahl bounds)
python3 scripts/profile_perf.py bench_nbody target_alloc_short --runtime baseline-release
```

## Layout

```text
python-runtime-lab/
├── cpython.version             Pinned upstream CPython tag and commit (v3.15.3)
├── docs/
│   └── optimization-strategy.md  Strategy, objective function, primary-source verification
├── patches/
│   └── instrumentation/        Tracked patches applied only to pystats builds
├── experiments/                JSON experiment definitions (smoke, aa-noise, baseline-suite)
├── benchmarks/                 6 general (bench_*) + 5 targeted (target_*) + smoke workloads
├── allocators/                 Optional C allocator hook wrappers (PYMEM_DOMAIN_OBJ)
├── instrumentation/            Notes on Py_STATS, perf, and optional tools
├── results/
│   ├── raw/                    Ignored raw JSON outputs
│   └── reports/                Committed analysis reports (baseline-report.md)
├── scripts/
│   ├── build.sh / build.py     Fetch and build CPython configurations
│   ├── benchmark.sh / run.py   Isolated multi-process benchmark runner
│   ├── worker.py               Single-process timing & tracemalloc/GC worker
│   ├── score.py                Constrained multi-objective scorer (J + epsilon gate)
│   ├── instrument.py           Phase 2 Py_STATS & hardware PMU collector
│   ├── profile_perf.py         Phase 3 perf sampling & Amdahl upper-bound analyzer
│   └── compare.py              Side-by-side comparison of saved result files
└── tests/                      Harness and scorer unit tests
```

## Adding an Experiment or CPython Modification

- **New workload**: copy `benchmarks/smoke.py` with `prepare(n)`, `run(state)`, and `verify(result, n)`, then add an experiment JSON in `experiments/`.
- **Variant fields**: `name`, `runtime` (`baseline-*`, `experimental-*`, or interpreter path), `jit` (`default`|`on`|`off`), `malloc`, `gc`, `gc_threshold`, `allocator`.
- **CPython changes (Phase 4)**: edit `./cpython` (branch `optimization-experiments`), run `bash scripts/build.sh release jit debug --experimental`, compare against `baseline-*`, and save reusable changes under `patches/`.

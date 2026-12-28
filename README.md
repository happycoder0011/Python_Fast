# Python Runtime Lab

A small lab for experimenting with CPython memory management and object lifetimes while keeping Python syntax unchanged. The untouched interpreter is kept separate from the editable one, so every change can be compared against the same baseline.

This is the initial harness. It contains only a smoke workload; the actual experiment has not been chosen yet.

## Setup

Requirements: Git, a C compiler, make, and Python 3.9 or newer to run the setup scripts. The harness itself uses only the Python standard library. No GPU is needed.

**macOS**

```bash
xcode-select --install
# Optional, for additional standard-library modules:
brew install openssl@3 libffi sqlite xz pkg-config
```

**Debian / Ubuntu**

```bash
sudo apt-get install build-essential pkg-config zlib1g-dev libffi-dev \
  libbz2-dev liblzma-dev libsqlite3-dev libssl-dev
```

**Build**

```bash
bash scripts/build.sh both
```

The first build downloads the CPython version pinned in `cpython.version` (v3.14.11) into `./cpython`. It builds an untouched baseline in two configurations:

- `.builds/baseline-release/`: optimized interpreter for performance measurements.
- `.builds/baseline-debug/`: `--with-pydebug` interpreter for correctness checks.

Use `bash scripts/build.sh release` to build only the release interpreter and save disk space. Set `JOBS=4` to limit parallel compilation. Both configurations together use roughly 1 GB including source. Nothing is installed globally. To change compiler flags, delete the relevant directory under `.builds/` and rebuild with, for example, `CFLAGS="-O2" bash scripts/build.sh release`.

## Run

```bash
bash scripts/benchmark.sh smoke
bash scripts/benchmark.sh smoke-debug
python3 -m unittest discover -s tests -v
bash scripts/benchmark.sh --list
```

Override the size or number of repetitions:

```bash
bash scripts/benchmark.sh smoke --n 100000 --repeats 7
```

Each run saves a JSON file in `results/raw/`. Compare saved files with:

```bash
python3 scripts/compare.py results/raw/first.json results/raw/second.json
```

## Layout

```text
python-runtime-lab/
├── cpython.version          Pinned upstream CPython tag and commit
├── cpython/                 Editable CPython checkout (downloaded, ignored by this repo)
├── .cpython-baseline/       Separate untouched checkout at the pinned commit (ignored)
├── .builds/                 Out-of-tree interpreter builds and allocator extensions (ignored)
├── experiments/             JSON experiment definitions; start here
├── benchmarks/              Workloads; smoke.py is the minimal example
├── allocators/
│   ├── baseline/            C wrapper that forwards to the existing allocator and counts calls
│   ├── arena/               Reserved for future experiments
│   └── custom/              Reserved for future experiments
├── instrumentation/         Notes on memory and GC measurement
├── results/                 Generated JSON results (ignored)
├── scripts/
│   ├── build.sh / build.py  Fetch and build CPython
│   ├── benchmark.sh         Run an experiment
│   ├── run.py               Experiment runner
│   ├── worker.py            Measurements inside an isolated process
│   └── compare.py           Compare saved results
└── tests/                   Harness tests
```

CPython is a pinned upstream dependency rather than a Git submodule, so a normal clone of this repository stays small. The build script fetches it automatically.

## Adding an experiment

1. Copy `benchmarks/smoke.py` to a new file such as `benchmarks/short_lived.py`. Implement:
   - `prepare(n)`: optional setup excluded from measurement; returns the input for `run`.
   - `run(state)`: the measured workload; returns a JSON-serializable result.
   - `verify(result, n)`: raises an error if the result is wrong.
2. Copy `experiments/smoke.json` to `experiments/my_experiment.json` and edit it.
3. Run `bash scripts/benchmark.sh my_experiment`.

The first variant is the control used to calculate speedups. A variant supports:

| Field | Meaning |
|---|---|
| `name` | Unique label for the variant |
| `runtime` | `baseline-release`, `baseline-debug`, `experimental-release`, `experimental-debug`, or a path containing `/` to another interpreter (for example PyPy) |
| `malloc` | `default`, `malloc`, `pymalloc`, `mimalloc`, or their debug variants |
| `gc` | `default` or `disabled` (disabling cyclic GC is only for diagnosis) |
| `gc_threshold` | List of one to three integers passed to `gc.set_threshold` |
| `allocator` | Directory name under `allocators/` containing `allocator.c` |

Experiment-level fields are `description`, `workloads`, `n`, `repeats`, `warmup`, `profile`, and `variants`.

## Changing the allocator or CPython

**Allocator wrapper (easier starting point).** Copy `allocators/baseline/allocator.c` to `allocators/custom/allocator.c`, edit it, and set `"allocator": "custom"` in a variant. The runner compiles it automatically for the selected interpreter. The extension must export the module `lab_allocator` with `install()`, `uninstall()`, and `stats()`. Because it is installed after interpreter startup, it must forward to the existing allocator, and it must be thread-safe.

**CPython internals.** Edit `./cpython`, which starts on the local branch `memory-runtime-experiments`, then build:

```bash
bash scripts/build.sh both --experimental
```

Set a variant's `runtime` to `experimental-release` or `experimental-debug`. The baseline remains unchanged. Save any CPython changes you want to keep in this repository as a patch, for example:

```bash
mkdir -p patches
git -C cpython diff > patches/my-change.patch
```

Relevant source files in the pinned version: `Objects/obmalloc.c`, `Objects/object.c`, `Modules/gcmodule.c`, `Python/gc.c`, `Include/object.h`, and `Include/internal/pycore_object.h`.

## Measurements

Every repetition starts a fresh interpreter process. The runner clears inherited `PYTHON*` environment variables, fixes the hash seed, warms up the workload, and rotates the order of variants. It checks each result and fails if variants disagree.

- **Timing runs** record wall-clock time, CPU time, peak RSS of the whole process, and GC collection counts.
- **A separate profiled run** records tracemalloc peak and current memory and GC pause times, so profiling overhead does not affect the timing results.
- Results also include machine details, Python version, compiler flags, CPython commit, and hashes of workloads and allocators.

See [instrumentation/README.md](instrumentation/README.md) for limitations and optional profiling tools. The smoke workload is only a setup check; its numbers should not be used to draw performance conclusions.

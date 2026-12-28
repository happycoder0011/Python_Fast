#!/usr/bin/env python3
"""Build pinned CPython 3.15 configurations (baseline or experimental)."""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALL_MODES = ("release", "jit", "debug", "pystats", "jit-perf")


def run(args, cwd=None, env=None, capture=False):
    p = subprocess.run(
        [str(a) for a in args],
        cwd=cwd,
        env=env,
        check=True,
        text=True,
        stdout=subprocess.PIPE if capture else None,
    )
    return p.stdout.strip() if capture else None


def git(path, *args, capture=False):
    return run(["git", "-C", path, *args], capture=capture)


def read_pin():
    pin = {}
    for line in (ROOT / "cpython.version").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            key, value = line.split("=", 1)
            pin[key] = value
    return pin


def fail(message):
    raise SystemExit(f"error: {message}")


def clang_major(compiler):
    try:
        out = subprocess.run(
            [compiler, "--version"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        ).stdout
    except OSError:
        return None
    if "Apple clang" in out:
        return None
    m = re.search(r"clang version\s+(\d+)\.", out)
    return int(m.group(1)) if m else None


def select_compiler():
    """Pick a C compiler. Prefer Clang >= 19 (ideally 21) for tail-call + ThinLTO."""
    if os.environ.get("CC"):
        cc = os.environ["CC"]
        return cc, clang_major(cc)
    for candidate in ("clang-21", "clang-20", "clang-19", "clang", "cc", "gcc"):
        path = shutil.which(candidate)
        if path:
            maj = clang_major(path)
            if candidate.startswith("clang") and maj is None and sys.platform == "darwin":
                # Apple Clang supports tail calls in recent Xcode, treat separately
                return path, None
            return path, maj
    fail("No C compiler found. See README.md for installation steps.")


def detect_llvm_dir():
    """Return LLVM_TOOLS_INSTALL_DIR if LLVM 21 is available via Homebrew on macOS."""
    if os.environ.get("LLVM_TOOLS_INSTALL_DIR"):
        return os.environ["LLVM_TOOLS_INSTALL_DIR"]
    if sys.platform == "darwin" and shutil.which("brew"):
        p = subprocess.run(
            ["brew", "--prefix", "llvm@21"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if p.returncode == 0 and p.stdout.strip() and Path(p.stdout.strip()).is_dir():
            return p.stdout.strip()
    return None


def apply_tracked_patches(src_dir, subdir=None):
    """Apply tracked *.patch files in patches/ (or patches/<subdir>/) if not already applied."""
    patches_dir = ROOT / "patches" / subdir if subdir else ROOT / "patches"
    if not patches_dir.is_dir():
        return []
    applied = []
    for patch in sorted(patches_dir.glob("*.patch")):
        # Check if already applied (reverse check succeeds)
        rev = subprocess.run(
            ["git", "-C", str(src_dir), "apply", "--reverse", "--check", str(patch)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if rev.returncode == 0:
            applied.append(patch.name)
            continue
        run(["git", "-C", str(src_dir), "apply", str(patch)])
        applied.append(patch.name)
    return applied


def dir_size_bytes(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            p = os.path.join(root, name)
            try:
                total += os.lstat(p).st_size
            except OSError:
                pass
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "modes",
        nargs="*",
        default=["release"],
        help="Build modes: release, jit, debug, pystats, or all (default: release)",
    )
    parser.add_argument(
        "--experimental",
        action="store_true",
        help="Build the editable ./cpython checkout instead of the untouched baseline",
    )
    parser.add_argument(
        "--no-pgo",
        action="store_true",
        help="Skip --enable-optimizations (PGO) on release/jit builds (not recommended for benchmarks)",
    )
    parser.add_argument(
        "--no-lto",
        action="store_true",
        help="Skip --with-lto on release/jit builds",
    )
    parser.add_argument(
        "--no-tail-call",
        action="store_true",
        help="Skip --with-tail-call-interp even when compiler supports it",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove existing build directory before configuring",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        default=int(os.environ.get("JOBS", os.cpu_count() or 1)),
    )
    args = parser.parse_args()
    if args.jobs < 1:
        fail("--jobs must be at least 1")

    selected = []
    for m in args.modes:
        if m == "all":
            selected.extend(ALL_MODES)
        elif m == "both":
            selected.extend(["release", "debug"])
        elif m in ALL_MODES:
            selected.append(m)
        else:
            fail(f"Unknown mode '{m}'. Use: {', '.join(ALL_MODES)}, both, or all")
    # deduplicate preserving order
    modes = list(dict.fromkeys(selected))

    for tool in ("git", "make"):
        if not shutil.which(tool):
            fail(f"Missing required tool: {tool}. See README.md for installation steps.")

    cc, clang_ver = select_compiler()
    pin = read_pin()
    src = ROOT / "cpython"
    if not src.exists():
        print(f"Fetching CPython {pin['CPYTHON_TAG']}...", flush=True)
        run(["git", "clone", "--depth", "1", "--branch", pin["CPYTHON_TAG"], pin["CPYTHON_URL"], src])
        actual = git(src, "rev-parse", "HEAD", capture=True)
        if actual != pin["CPYTHON_COMMIT"]:
            fail(f"Unexpected CPython commit: {actual} (expected {pin['CPYTHON_COMMIT']})")
        git(src, "checkout", "-b", "optimization-experiments")
    if not (src / ".git").exists():
        fail(f"{src} exists but is not a Git checkout")

    if args.experimental:
        build_src = src
        prefix = "experimental"
        applied_patches = apply_tracked_patches(build_src)
    else:
        build_src = ROOT / ".cpython-baseline"
        prefix = "baseline"
        if not build_src.exists():
            git(src, "worktree", "add", "--detach", build_src, pin["CPYTHON_COMMIT"])
        actual = git(build_src, "rev-parse", "HEAD", capture=True)
        if actual != pin["CPYTHON_COMMIT"]:
            fail(f"Baseline checkout is at {actual}, expected {pin['CPYTHON_COMMIT']}")
        if git(build_src, "status", "--porcelain", "--untracked-files=no", capture=True):
            fail("Baseline checkout has local modifications. Make changes in ./cpython instead.")
        applied_patches = []

    llvm_dir = detect_llvm_dir()
    can_tail_call = (not args.no_tail_call) and (
        (clang_ver is not None and clang_ver >= 19)
        or (sys.platform == "darwin" and "clang" in Path(cc).name)
    )

    for kind in modes:
        t0 = time.monotonic()
        kind_src = build_src
        kind_patches = list(applied_patches)
        if kind == "pystats" and not args.experimental:
            kind_src = ROOT / ".cpython-pystats"
            if not kind_src.exists():
                git(src, "worktree", "add", "--detach", kind_src, pin["CPYTHON_COMMIT"])
            kind_patches = apply_tracked_patches(kind_src, "instrumentation")
        elif kind == "jit-perf":
            kind_src = ROOT / (".cpython-experimental-jit-perf" if args.experimental else ".cpython-jit-perf")
            if not kind_src.exists():
                git(src, "worktree", "add", "--detach", kind_src, pin["CPYTHON_COMMIT"])
            kind_patches = apply_tracked_patches(kind_src) if args.experimental else []
            perf_patch = ROOT / "patches" / "instrumentation" / "0003-jit-perf-map.patch"
            if perf_patch.exists():
                rev = subprocess.run(["git", "-C", str(kind_src), "apply", "--reverse", "--check", str(perf_patch)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if rev.returncode != 0:
                    run(["git", "-C", str(kind_src), "apply", str(perf_patch)])
                kind_patches = kind_patches + [perf_patch.name]
        elif kind == "pystats" and args.experimental:
            kind_src = ROOT / ".cpython-experimental-pystats"
            if not kind_src.exists():
                git(src, "worktree", "add", "--detach", kind_src, pin["CPYTHON_COMMIT"])
            kind_patches = apply_tracked_patches(kind_src) + apply_tracked_patches(kind_src, "instrumentation")
        directory = ROOT / ".builds" / f"{prefix}-{kind}"
        if args.clean and directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True, exist_ok=True)

        flags = ["--without-ensurepip", "--with-mimalloc"]
        if kind != "debug":
            flags.append("--disable-test-modules")
        if kind in ("release", "jit"):
            if not args.no_pgo:
                flags.append("--enable-optimizations")
            if not args.no_lto:
                flags.append("--with-lto=thin" if clang_ver is not None else "--with-lto")
            if can_tail_call:
                flags.append("--with-tail-call-interp")
            if kind == "jit":
                flags.append("--enable-experimental-jit=yes")
            else:
                flags.append("--enable-experimental-jit=no")
        elif kind == "debug":
            flags.extend(["--with-pydebug", "--enable-experimental-jit=yes"])
        elif kind == "jit-perf":
            flags.extend(["--enable-experimental-jit=yes"])
            if can_tail_call:
                flags.append("--with-tail-call-interp")
        elif kind == "pystats":
            flags.extend(["--enable-pystats", "--enable-experimental-jit=yes"])
            if can_tail_call:
                flags.append("--with-tail-call-interp")

        env = os.environ.copy()
        env["CC"] = cc
        if llvm_dir:
            env["LLVM_TOOLS_INSTALL_DIR"] = llvm_dir
        # Use lld when building with Clang + ThinLTO on Linux if available
        if clang_ver is not None and sys.platform.startswith("linux"):
            llvm_bin = Path(f"/usr/lib/llvm-{clang_ver}/bin")
            if llvm_bin.is_dir():
                env["PATH"] = f"{llvm_bin}:{env.get('PATH', '')}"
            if (llvm_bin / "ld.lld").exists() or shutil.which("ld.lld"):
                env["LDFLAGS"] = (env.get("LDFLAGS", "") + " -fuse-ld=lld").strip()
            elif shutil.which(f"ld.lld-{clang_ver}"):
                env["LDFLAGS"] = (env.get("LDFLAGS", "") + f" -fuse-ld=lld-{clang_ver}").strip()
            llvm_ar = str(llvm_bin / "llvm-ar") if (llvm_bin / "llvm-ar").exists() else (shutil.which(f"llvm-ar-{clang_ver}") or shutil.which("llvm-ar"))
            if llvm_ar:
                env["AR"] = llvm_ar
                env["LLVM_AR"] = llvm_ar
            llvm_prof = str(llvm_bin / "llvm-profdata") if (llvm_bin / "llvm-profdata").exists() else (shutil.which(f"llvm-profdata-{clang_ver}") or shutil.which("llvm-profdata"))
            if llvm_prof:
                env["LLVM_PROFDATA"] = llvm_prof

        if not (directory / "Makefile").exists():
            if sys.platform == "darwin" and shutil.which("brew"):
                for pkg in ("openssl@3", "libffi", "sqlite", "xz"):
                    p = subprocess.run(
                        ["brew", "--prefix", pkg],
                        text=True,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                    location = Path(p.stdout.strip())
                    if p.returncode == 0 and p.stdout.strip() and location.is_dir():
                        env["CPPFLAGS"] = (env.get("CPPFLAGS", "") + f" -I{location}/include").strip()
                        env["LDFLAGS"] = (env.get("LDFLAGS", "") + f" -L{location}/lib").strip()
                        existing = env.get("PKG_CONFIG_PATH", "")
                        env["PKG_CONFIG_PATH"] = (existing + ":" if existing else "") + f"{location}/lib/pkgconfig"
            print(f"[{prefix}-{kind}] Configuring with CC={cc} flags={' '.join(flags)}", flush=True)
            run([kind_src / "configure", *flags], cwd=directory, env=env)

        print(f"[{prefix}-{kind}] Building with -j{args.jobs}...", flush=True)
        run(["make", f"-j{args.jobs}"], cwd=directory, env=env)

        executable = directory / "python.exe"
        if not executable.exists():
            executable = directory / "python"
        version = run([executable, "--version"], capture=True)
        elapsed = time.monotonic() - t0
        size_mb = dir_size_bytes(directory) / (1024 * 1024)
        meta = {
            "name": f"{prefix}-{kind}",
            "version": version,
            "cpython_tag": pin["CPYTHON_TAG"],
            "cpython_commit": pin["CPYTHON_COMMIT"],
            "cc": cc,
            "clang_major": clang_ver,
            "configure_flags": flags,
            "applied_patches": kind_patches,
            "build_seconds": round(elapsed, 1),
            "build_dir_mib": round(size_mb, 1),
        }
        (directory / "lab-build-meta.json").write_text(json.dumps(meta, indent=2) + "\n")
        print(
            f"Built {prefix}-{kind}: {executable} ({version}) in {elapsed:.1f}s ({size_mb:.1f} MiB)",
            flush=True,
        )


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode or 1)

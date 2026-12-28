#!/usr/bin/env python3
"""Build pinned, untouched CPython or the editable cpython/ checkout."""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(args, cwd=None, env=None, capture=False):
    p = subprocess.run([str(a) for a in args], cwd=cwd, env=env, check=True,
                       text=True, stdout=subprocess.PIPE if capture else None)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", nargs="?", default="release", choices=["release", "debug", "both"])
    parser.add_argument("--experimental", action="store_true",
                        help="Build the editable ./cpython checkout instead of the untouched baseline")
    parser.add_argument("--jobs", type=int, default=int(os.environ.get("JOBS", os.cpu_count() or 1)))
    args = parser.parse_args()
    if args.jobs < 1:
        fail("--jobs must be at least 1")

    for tool in ("git", "cc", "make"):
        if not shutil.which(tool):
            fail(f"Missing required tool: {tool}. See README.md for installation steps.")

    pin = read_pin()
    src = ROOT / "cpython"
    if not src.exists():
        print(f"Fetching CPython {pin['CPYTHON_TAG']}...", flush=True)
        run(["git", "clone", "--depth", "1", "--branch", pin["CPYTHON_TAG"], pin["CPYTHON_URL"], src])
        actual = git(src, "rev-parse", "HEAD", capture=True)
        if actual != pin["CPYTHON_COMMIT"]:
            fail(f"Unexpected CPython commit: {actual} (expected {pin['CPYTHON_COMMIT']})")
        git(src, "checkout", "-b", "memory-runtime-experiments")
    if not (src / ".git").exists():
        fail(f"{src} exists but is not a Git checkout")

    if args.experimental:
        build_src = src
        prefix = "experimental"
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

    kinds = ["release", "debug"] if args.mode == "both" else [args.mode]
    for kind in kinds:
        directory = ROOT / ".builds" / f"{prefix}-{kind}"
        directory.mkdir(parents=True, exist_ok=True)
        flags = ["--without-ensurepip", "--disable-test-modules", "--with-mimalloc"]
        if kind == "debug":
            flags.append("--with-pydebug")
        if not (directory / "Makefile").exists():
            env = os.environ.copy()
            if sys.platform == "darwin" and shutil.which("brew"):
                # Homebrew libraries are often keg-only on Apple Silicon.
                for pkg in ("openssl@3", "libffi", "sqlite", "xz"):
                    p = subprocess.run(["brew", "--prefix", pkg], text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    location = Path(p.stdout.strip())
                    if p.returncode == 0 and p.stdout.strip() and location.is_dir():
                        env["CPPFLAGS"] = (env.get("CPPFLAGS", "") + f" -I{location}/include").strip()
                        env["LDFLAGS"] = (env.get("LDFLAGS", "") + f" -L{location}/lib").strip()
                        existing = env.get("PKG_CONFIG_PATH", "")
                        env["PKG_CONFIG_PATH"] = (existing + ":" if existing else "") + f"{location}/lib/pkgconfig"
            run([build_src / "configure", *flags], cwd=directory, env=env)
        run(["make", f"-j{args.jobs}"], cwd=directory)
        executable = directory / "python.exe"
        if not executable.exists():
            executable = directory / "python"
        run([executable, "--version"])
        print(f"Built {prefix}-{kind}: {executable}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as e:
        sys.exit(e.returncode or 1)

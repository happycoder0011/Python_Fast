#!/usr/bin/env bash
set -eo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
if [ -n "$PYTHON" ]; then
  exec "$PYTHON" "$ROOT/scripts/run.py" "$@"
elif [ -x "$ROOT/.builds/baseline-release/python.exe" ]; then
  exec "$ROOT/.builds/baseline-release/python.exe" "$ROOT/scripts/run.py" "$@"
elif [ -x "$ROOT/.builds/baseline-release/python" ]; then
  exec "$ROOT/.builds/baseline-release/python" "$ROOT/scripts/run.py" "$@"
else
  exec python3 "$ROOT/scripts/run.py" "$@"
fi

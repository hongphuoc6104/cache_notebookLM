#!/bin/sh
set -eu

# Thin POSIX wrapper around cross-OS install.py (Linux / macOS / WSL / Git Bash).
SOURCE="$0"
while [ -L "$SOURCE" ]; do
  DIR="$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)"
  case "$SOURCE" in
    -*) TARGET="$(readlink "./$SOURCE")" ;;
    *) TARGET="$(readlink "$SOURCE")" ;;
  esac
  case "$TARGET" in
    /*) SOURCE="$TARGET" ;;
    *) SOURCE="$DIR/$TARGET" ;;
  esac
done
REPO_DIR="$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)"

if command -v python3 >/dev/null 2>&1; then
  PY="python3"
elif command -v python >/dev/null 2>&1; then
  PY="python"
else
  echo "[install.sh] Error: Python 3.9+ is required but neither 'python3' nor 'python' was found on PATH." >&2
  exit 1
fi

exec "$PY" "$REPO_DIR/install.py" "$@"

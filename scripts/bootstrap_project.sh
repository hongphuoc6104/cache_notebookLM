#!/bin/sh
set -eu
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
SCRIPTS_DIR="$(CDPATH= cd -- "$(dirname -- "$SOURCE")" && pwd)"
PLUGIN_DIR="$(CDPATH= cd -- "$SCRIPTS_DIR/.." && pwd)"
if [ -x "$PLUGIN_DIR/.venv/bin/python" ]; then
  PY="$PLUGIN_DIR/.venv/bin/python"
elif [ -x "$PLUGIN_DIR/.venv/Scripts/python.exe" ]; then
  PY="$PLUGIN_DIR/.venv/Scripts/python.exe"
elif command -v python3 >/dev/null 2>&1; then
  PY="python3"
else
  PY="python"
fi
exec "$PY" "$SCRIPTS_DIR/bootstrap_project.py" "$@"

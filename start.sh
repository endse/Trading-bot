#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -x "$ROOT_DIR/.venv/Scripts/python.exe" ]; then
  PYTHON_BIN="$ROOT_DIR/.venv/Scripts/python.exe"
elif [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python"
else
  PYTHON_BIN="$(command -v python3 || command -v python)"
fi

if [ "${1:-}" = "--install" ]; then
  "$PYTHON_BIN" -m pip install -r "$ROOT_DIR/requirements.txt"
fi

if [ "${DEV_RELOAD:-0}" = "1" ]; then
  exec "$PYTHON_BIN" -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
else
  exec "$PYTHON_BIN" -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
fi

#!/usr/bin/env bash
# IOPN Bot — one-click launcher for macOS / Linux.
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[ERROR] python3 not found. Install Python 3.10+ first." >&2
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[setup] Creating virtual environment..."
  "$PY" -m venv .venv
fi

STAMP=".venv/.deps-installed"
NEED_INSTALL=1
if [ -f "$STAMP" ] && [ "$STAMP" -nt "requirements.txt" ]; then
  NEED_INSTALL=0
fi
if [ "$NEED_INSTALL" = "1" ]; then
  echo "[setup] Installing dependencies..."
  ./.venv/bin/python -m pip install --upgrade pip >/dev/null
  ./.venv/bin/python -m pip install -r requirements.txt
  touch "$STAMP"
fi

echo "[run] Starting IOPN Bot..."
exec ./.venv/bin/python app.py

#!/usr/bin/env bash
# Start the FastAPI backend with autoreload on 127.0.0.1:8000.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/backend"

if [ -x .venv/Scripts/python.exe ]; then
  PYTHON=".venv/Scripts/python.exe"
elif [ -x .venv/bin/python ]; then
  PYTHON=".venv/bin/python"
else
  PYTHON="${PYTHON:-python}"
fi

echo "[backend] $PYTHON -m uvicorn app.main:app --reload"
exec "$PYTHON" -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

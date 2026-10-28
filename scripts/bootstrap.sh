#!/usr/bin/env bash
# One-time setup: .env, infrastructure, backend deps, frontend deps.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [ ! -f .env ]; then
  cp .env.example .env
  echo "[env] created .env from .env.example (edit WORKSPACE_ROOTS if needed)"
else
  echo "[env] .env already exists"
fi

if command -v docker >/dev/null 2>&1; then
  echo "[infra] starting postgres + redis"
  docker compose up -d postgres redis
else
  echo "[infra] docker not found; start PostgreSQL (pgvector) and Redis manually"
fi

if command -v uv >/dev/null 2>&1; then
  echo "[backend] uv sync"
  (cd backend && uv sync)
elif [ -x backend/.venv/Scripts/python.exe ] || [ -x backend/.venv/bin/python ]; then
  echo "[backend] reusing existing backend/.venv"
else
  echo "[backend] uv not found and backend/.venv missing"
  echo "          install uv: https://docs.astral.sh/uv/getting-started/installation/"
fi

if command -v npm >/dev/null 2>&1; then
  if [ ! -d frontend/node_modules ]; then
    echo "[frontend] npm install"
    (cd frontend && npm install --no-audit --no-fund)
  else
    echo "[frontend] node_modules already present"
  fi
else
  echo "[frontend] npm not found; install Node.js 20+"
fi

echo
echo "Setup complete. Start the app in two terminals:"
echo "  bash scripts/dev-backend.sh"
echo "  bash scripts/dev-frontend.sh"
echo
echo "Then open http://localhost:5173 and connect examples/sample-python."

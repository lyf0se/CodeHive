#!/usr/bin/env bash
# Start the Vite dev server on http://localhost:5173.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT/frontend"

if [ ! -d node_modules ]; then
  echo "[frontend] installing dependencies"
  npm install --no-audit --no-fund
fi

echo "[frontend] starting Vite"
exec npm run dev

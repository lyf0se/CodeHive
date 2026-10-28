#!/usr/bin/env bash
# Register a bundled example workspace and start indexing.
# Usage: bash scripts/register_example.sh [python|java]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LANGUAGE="${1:-python}"
EXAMPLE="$ROOT/examples/sample-$LANGUAGE"

if [ ! -d "$EXAMPLE" ]; then
  echo "unknown example: $LANGUAGE (expected python or java)" >&2
  exit 1
fi

if command -v cygpath >/dev/null 2>&1; then
  TARGET="$(cygpath -m "$EXAMPLE")"
else
  TARGET="$EXAMPLE"
fi

if [ -x "$ROOT/backend/.venv/Scripts/python.exe" ]; then
  PYTHON="$ROOT/backend/.venv/Scripts/python.exe"
elif [ -x "$ROOT/backend/.venv/bin/python" ]; then
  PYTHON="$ROOT/backend/.venv/bin/python"
else
  PYTHON="python"
fi

echo "[example] registering $TARGET"
RESPONSE="$(curl -sS -X POST "http://127.0.0.1:8000/api/workspaces/local" \
  -H "Content-Type: application/json" \
  --data-binary "$("$PYTHON" -c 'import json,sys; print(json.dumps({"path": sys.argv[1], "name": "sample-" + sys.argv[2]}))' "$TARGET" "$LANGUAGE")")"

WORKSPACE_ID="$(printf '%s' "$RESPONSE" | "$PYTHON" -c 'import json,sys
payload = json.load(sys.stdin)
if "id" not in payload:
    raise SystemExit("registration failed: " + json.dumps(payload))
print(payload["id"])')"

echo "[example] workspace id: $WORKSPACE_ID"
curl -sS -X POST "http://127.0.0.1:8000/api/workspaces/$WORKSPACE_ID/index" \
  -H "Content-Type: application/json" \
  --data-binary '{"force": false}'
echo
echo "[example] indexed job queued. Open http://localhost:5173/w/$WORKSPACE_ID/overview"

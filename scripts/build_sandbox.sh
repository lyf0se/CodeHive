#!/usr/bin/env bash
# Build both sandbox images. Requires a running Docker daemon.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! docker info >/dev/null 2>&1; then
  echo "[sandbox] Docker daemon is not running. Start Docker Desktop first."
  exit 1
fi

echo "[sandbox] building codehive/sandbox-python:0.1"
docker build -t codehive/sandbox-python:0.1 sandbox/python

echo "[sandbox] building codehive/sandbox-java:0.1 (warms Maven cache)"
docker build -t codehive/sandbox-java:0.1 sandbox/java

echo "[sandbox] done. Set SANDBOX_MODE=docker in .env to use them."

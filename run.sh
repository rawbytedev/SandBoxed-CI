#!/usr/bin/env bash
# Start SandBoxed-CI from its own directory. Safe for systemd and manual use.
set -euo pipefail

cd "$(dirname "$0")"

HOST="${APP_HOST:-0.0.0.0}"
PORT="${APP_PORT:-8000}"

# Prefer the project virtualenv; fall back to whatever python3 is on PATH.
if [ -x ".venv/bin/python" ]; then
  PYTHON=".venv/bin/python"
else
  PYTHON="${PYTHON:-python3}"
fi

if [ ! -f ".env" ]; then
  echo "warning: .env not found; running with defaults from the environment" >&2
fi

exec "$PYTHON" -m uvicorn app.main:app --host "$HOST" --port "$PORT"

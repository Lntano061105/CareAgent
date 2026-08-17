#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
UV_BIN="${SMARTCARE_UV_BIN:-${HOME}/.local/bin/uv}"
DATABASE="${SMARTCARE_DASHBOARD_DB:-data/dashboard_live.db}"
HOST="${SMARTCARE_DASHBOARD_HOST:-127.0.0.1}"
PORT="${SMARTCARE_DASHBOARD_PORT:-8765}"

cd "${PROJECT_ROOT}"
export PYTHONPATH="${PYTHONPATH:-src}"

exec "${UV_BIN}" run --python 3.12 python -m smartcare_agent.dashboard \
  --db "${DATABASE}" \
  --host "${HOST}" \
  --port "${PORT}" \
  --fresh-start \
  --confirm-fresh-start DELETE_ALL_SMARTCARE_DATA \
  "$@"

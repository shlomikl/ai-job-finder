#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

HOST=""
PORT="8765"
REFRESH_INTERVAL="3600"
REFRESH_ON_START=0
NO_AUTH=0
INSTALL_DEPS=0
INIT_DB=0

usage() {
  cat <<'EOF'
AI Job Finder — Linux Launcher

Usage: ./start.sh [options]

Options:
  --host HOST               Bind host (default: 127.0.0.1 or JOB_FINDER_HOST from .env)
  --port PORT               Server port (default: 8765)
  --refresh-interval SEC    Auto-refresh interval in seconds (default: 3600; 0 disables)
  --refresh-on-start        Trigger an initial background refresh on startup
  --no-auth                 Disable multi-user login for single-user local usage
  --install-deps            Install optional extras (pypdf + psycopg[binary]) via pip
  --init-db                 Initialize PostgreSQL schema before starting the server
  -h, --help                Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --host)
      HOST="$2"
      shift 2
      ;;
    --port)
      PORT="$2"
      shift 2
      ;;
    --refresh-interval)
      REFRESH_INTERVAL="$2"
      shift 2
      ;;
    --refresh-on-start)
      REFRESH_ON_START=1
      shift
      ;;
    --no-auth)
      NO_AUTH=1
      shift
      ;;
    --install-deps)
      INSTALL_DEPS=1
      shift
      ;;
    --init-db)
      INIT_DB=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

# Activate local virtual environment if present
if [[ -f ".venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source ".venv/bin/activate"
elif [[ -f "venv/bin/activate" ]]; then
  # shellcheck disable=SC1091
  source "venv/bin/activate"
fi

# Verify Python 3.11+
PYTHON_BIN=""
for candidate in python3 python; do
  if command -v "$candidate" >/dev/null 2>&1; then
    if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
      PYTHON_BIN="$candidate"
      break
    fi
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "Error: Python 3.11+ is required but was not found on PATH." >&2
  exit 1
fi

# Load .env if present (safe export)
if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

# Ensure runtime directories exist
mkdir -p data reports resumes config

if [[ "$INSTALL_DEPS" -eq 1 ]]; then
  echo "Installing optional PDF and PostgreSQL dependencies (.[all])..."
  "$PYTHON_BIN" -m pip install -e ".[all]"
fi

if [[ "$INIT_DB" -eq 1 ]]; then
  echo "Initializing PostgreSQL database schema..."
  "$PYTHON_BIN" -m job_finder db init
fi

CMD_ARGS=("$PYTHON_BIN" -m job_finder serve --port "$PORT" --refresh-interval "$REFRESH_INTERVAL")
if [[ -n "$HOST" ]]; then
  CMD_ARGS+=(--host "$HOST")
fi
if [[ "$REFRESH_ON_START" -eq 1 ]]; then
  CMD_ARGS+=(--refresh-on-start)
fi
if [[ "$NO_AUTH" -eq 1 ]]; then
  CMD_ARGS+=(--no-auth)
fi

echo "Starting AI Job Finder on port $PORT (hourly refresh=${REFRESH_INTERVAL}s)..."
exec "${CMD_ARGS[@]}"

#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT/ai-chat-backend"
FRONTEND_DIR="$ROOT/ai-chat-frontend"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ERROR] python3 (3.11+) is required." >&2
  exit 1
fi
if ! command -v npm >/dev/null 2>&1; then
  echo "[ERROR] Node.js (22.12+) / npm is required." >&2
  exit 1
fi

echo "[1/4] Preparing Python virtual environment..."
if [ ! -x "$BACKEND_DIR/.venv/bin/python" ]; then
  python3 -m venv "$BACKEND_DIR/.venv"
fi

echo "[2/4] Installing full core backend dependencies (including local semantic memory retrieval via requirements-core.txt; first run may take several minutes)..."
"$BACKEND_DIR/.venv/bin/python" -m pip install -r "$BACKEND_DIR/requirements-core.txt"

if [ ! -f "$BACKEND_DIR/.env" ]; then
  echo "[INFO] Creating initial .env from .env.example..."
  cp "$BACKEND_DIR/.env.example" "$BACKEND_DIR/.env"
fi

echo "[3/4] Checking frontend dependencies..."
if [ ! -d "$FRONTEND_DIR/node_modules" ]; then
  (cd "$FRONTEND_DIR" && npm install)
fi

BACKEND_PID=""
FRONTEND_PID=""
cleanup() {
  echo ""
  echo "Stopping MIRROW..."
  [ -n "$FRONTEND_PID" ] && kill "$FRONTEND_PID" 2>/dev/null || true
  [ -n "$BACKEND_PID" ] && kill "$BACKEND_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

echo "[4/4] Starting MIRROW backend (8005) and frontend (5173)..."
(cd "$BACKEND_DIR" && "$BACKEND_DIR/.venv/bin/python" main.py) &
BACKEND_PID=$!
sleep 3
(cd "$FRONTEND_DIR" && npm run dev) &
FRONTEND_PID=$!
sleep 3

URL="http://127.0.0.1:5173"
if command -v open >/dev/null 2>&1; then
  open "$URL" || true
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL" || true
fi

echo "[OK] MIRROW running at $URL (press Ctrl+C to stop)."
wait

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

VENV_PYTHON="$BACKEND_DIR/.venv/bin/python"
echo "[1/4] Preparing Python virtual environment..."
if [ ! -x "$VENV_PYTHON" ]; then
  python3 -m venv "$BACKEND_DIR/.venv"
fi

OS_NAME="$(uname -s || true)"
if [ "$OS_NAME" = "Linux" ]; then
  if ! "$VENV_PYTHON" -B -c "import torch" >/dev/null 2>&1; then
    USE_CPU_TORCH=0
    if [ "${MIRROW_TORCH_DEVICE:-}" = "cpu" ]; then
      USE_CPU_TORCH=1
    elif ! (command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1); then
      USE_CPU_TORCH=1
    fi
    if [ "$USE_CPU_TORCH" = "1" ]; then
      echo "[2/4] No NVIDIA GPU detected on Linux; pre-installing CPU-only PyTorch (~200 MB) to skip ~6 GB CUDA dependencies..."
      "$VENV_PYTHON" -m pip install --index-url https://download.pytorch.org/whl/cpu torch
    fi
  fi
fi

echo "[2/4] Installing full core backend dependencies (including local semantic memory retrieval via requirements-core.txt; first run may take several minutes)..."
"$VENV_PYTHON" -m pip install -r "$BACKEND_DIR/requirements-core.txt"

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

"$VENV_PYTHON" -B "$ROOT/scripts/launch_verify.py" check-ports --ports 8005 5173

echo "[4/4] Starting MIRROW backend (8005) and frontend (5173)..."
(cd "$BACKEND_DIR" && exec "$VENV_PYTHON" main.py) &
BACKEND_PID=$!
"$VENV_PYTHON" -B "$ROOT/scripts/launch_verify.py" wait-service --kind backend --pid "$BACKEND_PID" --url "http://127.0.0.1:8005/api/setup/status" --timeout 45

(cd "$FRONTEND_DIR" && exec npm run dev -- --host "${MIRROW_FRONTEND_HOST:-127.0.0.1}") &
FRONTEND_PID=$!
"$VENV_PYTHON" -B "$ROOT/scripts/launch_verify.py" wait-service --kind frontend --pid "$FRONTEND_PID" --url "http://127.0.0.1:5173" --timeout 30

URL="http://127.0.0.1:5173"
if command -v open >/dev/null 2>&1; then
  open "$URL" || true
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "$URL" || true
fi

echo "[OK] MIRROW verified running at $URL (backend PID $BACKEND_PID, frontend PID $FRONTEND_PID; press Ctrl+C to stop)."
wait

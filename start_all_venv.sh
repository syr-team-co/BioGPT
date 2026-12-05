#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

VENV_DIR="${VENV_DIR:-.venv}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
REDIS_CONTAINER="${REDIS_CONTAINER:-syrbiogpt-redis-local}"
FLUSH_REDIS_ON_START="${FLUSH_REDIS_ON_START:-false}"
START_FRONTEND="${START_FRONTEND:-true}"
FRONTEND_DIR="${FRONTEND_DIR:-front_archive}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"
FRONTEND_PID=""
RUNNER_PID=""

export PIP_INDEX_URL="${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"
export PIP_TRUSTED_HOST="${PIP_TRUSTED_HOST:-pypi.tuna.tsinghua.edu.cn}"

# If Windows/VPN proxy is available in WSL, use it unless caller already set proxy.
export HTTP_PROXY="${HTTP_PROXY:-http://172.31.128.1:7890}"
export HTTPS_PROXY="${HTTPS_PROXY:-http://172.31.128.1:7890}"
export NO_PROXY="${NO_PROXY:-localhost,127.0.0.1,172.31.128.1,backend,redis,flower,frontend}"
export http_proxy="${http_proxy:-$HTTP_PROXY}"
export https_proxy="${https_proxy:-$HTTPS_PROXY}"
export no_proxy="${no_proxy:-$NO_PROXY}"

run_docker() {
  if docker ps >/dev/null 2>&1; then
    docker "$@"
  else
    sg docker -c "docker $*"
  fi
}

cleanup_children() {
  if [ -n "${FRONTEND_PID:-}" ] && ps -p "$FRONTEND_PID" >/dev/null 2>&1; then
    kill "$FRONTEND_PID" 2>/dev/null || true
  fi
  if [ -n "${RUNNER_PID:-}" ] && ps -p "$RUNNER_PID" >/dev/null 2>&1; then
    kill "$RUNNER_PID" 2>/dev/null || true
  fi
}

start_frontend() {
  if [ "$START_FRONTEND" != "true" ]; then
    echo "ℹ️ Frontend auto-start disabled (START_FRONTEND=false)."
    return 0
  fi

  if [ ! -d "$FRONTEND_DIR" ]; then
    echo "⚠️ Frontend directory not found: $FRONTEND_DIR; skipping frontend."
    return 0
  fi

  if ! command -v npm >/dev/null 2>&1; then
    echo "⚠️ npm not found; skipping frontend auto-start. Install Node.js/npm or run frontend manually."
    return 0
  fi

  echo "🟢 [7/8] Starting Frontend Dev Server..."
  (
    cd "$FRONTEND_DIR"
    if [ ! -d node_modules ]; then
      echo "📦 Installing frontend dependencies..."
      npm install
    fi
    exec npm start -- --port "$FRONTEND_PORT"
  ) > "$FRONTEND_DIR/frontend.log" 2>&1 &
  FRONTEND_PID=$!
  echo "   ✅ Frontend started (PID: $FRONTEND_PID, URL: http://localhost:$FRONTEND_PORT, Log: $FRONTEND_DIR/frontend.log)"
}

# The Flask/Celery app uses Docker SDK directly, so the whole process must be
# in the docker group, not just individual docker CLI commands.
if ! docker ps >/dev/null 2>&1 && [ "${SYRBIOGPT_INSIDE_DOCKER_GROUP:-false}" != "true" ]; then
  if sg docker -c 'docker ps >/dev/null 2>&1'; then
    echo "🐳 Current shell cannot access Docker directly; restarting under docker group..."
    exec sg docker -c "cd '$PROJECT_ROOT' && SYRBIOGPT_INSIDE_DOCKER_GROUP=true VENV_DIR='$VENV_DIR' PYTHON_BIN='$PYTHON_BIN' REDIS_CONTAINER='$REDIS_CONTAINER' FLUSH_REDIS_ON_START='$FLUSH_REDIS_ON_START' START_FRONTEND='$START_FRONTEND' FRONTEND_DIR='$FRONTEND_DIR' FRONTEND_PORT='$FRONTEND_PORT' PIP_INDEX_URL='$PIP_INDEX_URL' PIP_TRUSTED_HOST='$PIP_TRUSTED_HOST' HTTP_PROXY='$HTTP_PROXY' HTTPS_PROXY='$HTTPS_PROXY' NO_PROXY='$NO_PROXY' ./start_all_venv.sh"
  fi
fi

echo "🚀 Starting Project Dr.Bio (venv/pip mode)..."

# --- 0. Python venv ---
echo "🐍 [0/7] Preparing Python virtualenv: $VENV_DIR"

if [ -d "$VENV_DIR" ] && [ ! -f "$VENV_DIR/bin/activate" ]; then
  echo "   ⚠️ Found incomplete virtualenv at $VENV_DIR; removing it."
  rm -rf "$VENV_DIR"
fi

create_venv_or_explain() {
  if "$PYTHON_BIN" -m venv "$VENV_DIR"; then
    return 0
  fi

  echo "   ⚠️ python venv module unavailable; trying virtualenv via pip --user."
  rm -rf "$VENV_DIR"

  if "$PYTHON_BIN" -m pip --version >/dev/null 2>&1; then
    "$PYTHON_BIN" -m pip install --user --break-system-packages -U virtualenv
    "$PYTHON_BIN" -m virtualenv "$VENV_DIR"
    return 0
  fi

  cat >&2 <<'MSG'

❌ Cannot create Python virtualenv because this system has neither:
   - python3-venv / ensurepip
   - python3-pip

Choose ONE fix:

A) Recommended for normal users: use Docker Compose instead of local venv mode:

   ./start.sh --detach

B) If you specifically want local backend dev mode, install Python venv/pip first:

   sudo apt-get update
   sudo apt-get install -y python3-venv python3-pip
   rm -rf .venv
   ./start_all.sh

MSG
  return 1
}

if [ ! -x "$VENV_DIR/bin/python" ]; then
  create_venv_or_explain
fi

if [ ! -f "$VENV_DIR/bin/activate" ]; then
  echo "❌ Virtualenv is incomplete: missing $VENV_DIR/bin/activate" >&2
  echo "   Try: rm -rf $VENV_DIR && ./start_all.sh" >&2
  exit 1
fi

# shellcheck disable=SC1091
source "$VENV_DIR/bin/activate"
python -m pip install -U pip setuptools wheel
python -m pip install -r requirements.txt

echo "   ✅ Python environment ready: $(python --version)"

# --- 1. Clean old processes ---
echo "🧹 [1/7] Killing old local processes..."
pkill -9 -f "celery" 2>/dev/null || true
pkill -9 -f "flower" 2>/dev/null || true
pkill -9 -f "app.py" 2>/dev/null || true
if command -v fuser >/dev/null 2>&1; then
  fuser -k -9 5000/tcp 2>/dev/null || true
  fuser -k -9 5555/tcp 2>/dev/null || true
fi
echo "   ✅ Old processes cleaned."

# --- 2. Redis ---
echo "🟢 [2/7] Checking Redis..."
if command -v redis-cli >/dev/null 2>&1 && redis-cli ping >/dev/null 2>&1; then
  echo "   ✅ Existing Redis is running."
else
  echo "   🔄 Starting Redis via Docker container: $REDIS_CONTAINER"
  if ! run_docker inspect "$REDIS_CONTAINER" >/dev/null 2>&1; then
    run_docker run -d --name "$REDIS_CONTAINER" -p 6379:6379 redis:7-alpine >/dev/null
  else
    run_docker start "$REDIS_CONTAINER" >/dev/null || true
  fi
  sleep 2
fi

# Install redis-cli fallback is not required; verify with Python redis client.
python - <<'PY'
import redis
r = redis.Redis(host='127.0.0.1', port=6379, db=0)
print('   ✅ Redis ping:', r.ping())
PY

if [ "$FLUSH_REDIS_ON_START" = "true" ]; then
  echo "🔥 [3/7] Flushing Redis..."
  python - <<'PY'
import redis
redis.Redis(host='127.0.0.1', port=6379, db=0).flushall()
PY
  echo "   ✅ Redis memory cleared."
else
  echo "ℹ️ [3/7] Skip Redis FLUSHALL (set FLUSH_REDIS_ON_START=true to enable)."
fi

# --- 3. Ensure app dirs ---
echo "📁 [4/7] Ensuring runtime directories..."
mkdir -p files instance logs exports chroma_db
[ -f .env ] || cp .env.example .env
echo "   ✅ Runtime directories ready."

# --- 4. Durable BioLab runner ---
echo "🟢 [6/8] Starting durable BioLab task runner..."
EXISTING_RUNNER_PID="$(pgrep -o -f "backend.services.biolab.worker.worker_task_runner_service" || true)"
if [ -n "$EXISTING_RUNNER_PID" ]; then
  echo "   ✅ Reusing durable BioLab runner (PID: $EXISTING_RUNNER_PID)."
else
  python -m backend.services.biolab.worker.worker_task_runner_service > logs/biolab-runner.log 2>&1 &
  RUNNER_PID=$!
  echo "   ✅ BioLab runner started (PID: $RUNNER_PID, Log: logs/biolab-runner.log)"
fi

# --- 7. Frontend ---
start_frontend
trap cleanup_children EXIT INT TERM

# --- 8. Flask ---
echo "🟢 [8/8] Starting BioGPT Main App..."
echo "   Frontend local URL: http://localhost:$FRONTEND_PORT"
echo "   API backend local URL: http://localhost:5000"
python app.py

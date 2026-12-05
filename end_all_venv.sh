#!/usr/bin/env bash
set -euo pipefail

REDIS_CONTAINER="${REDIS_CONTAINER:-syrbiogpt-redis-local}"
FLUSH_REDIS_ON_STOP="${FLUSH_REDIS_ON_STOP:-false}"

run_docker() {
  if docker ps >/dev/null 2>&1; then
    docker "$@"
  else
    sg docker -c "docker $*"
  fi
}

echo "🛑 Stopping Project Dr.Bio (venv/pip mode)..."

pkill -f "app.py" 2>/dev/null || true
pkill -f "celery" 2>/dev/null || true
pkill -f "flower" 2>/dev/null || true

if command -v fuser >/dev/null 2>&1; then
  fuser -k 5000/tcp >/dev/null 2>&1 || true
  fuser -k 5555/tcp >/dev/null 2>&1 || true
fi

if [ "$FLUSH_REDIS_ON_STOP" = "true" ]; then
  if [ -x .venv/bin/python ]; then
    .venv/bin/python - <<'PY' || true
import redis
redis.Redis(host='127.0.0.1', port=6379, db=0).flushall()
PY
    echo "   ✅ Redis data flushed."
  fi
else
  echo "   ℹ️ Skip Redis FLUSHALL (set FLUSH_REDIS_ON_STOP=true to enable)."
fi

# Keep Redis container by default because it is harmless and speeds up next start.
# To stop it too: STOP_REDIS_CONTAINER=true ./end_all_venv.sh
if [ "${STOP_REDIS_CONTAINER:-false}" = "true" ]; then
  run_docker stop "$REDIS_CONTAINER" >/dev/null 2>&1 || true
  echo "   ✅ Redis container stopped."
fi

echo "✅ All local services stopped."

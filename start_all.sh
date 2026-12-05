#!/bin/bash

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"

# ================= 配置区域 =================
ENV_NAME="biogptweb" 
START_FRONTEND="${START_FRONTEND:-true}"
FRONTEND_DIR="${FRONTEND_DIR:-front_archive}"
FRONTEND_PORT="${FRONTEND_PORT:-3000}"
FRONTEND_PID=""
RUNNER_PID=""
# ===========================================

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

    echo "🟢 [6/7] Starting Frontend Dev Server..."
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

echo "🚀 Starting Project Dr.Bio (Clean Start)..."
FLUSH_REDIS_ON_START=${FLUSH_REDIS_ON_START:-false}

# --- 0. 激活 Conda 环境 / fallback 到 venv + pip ---
if ! command -v conda >/dev/null 2>&1; then
    echo "🐍 Conda not found; switching to venv/pip mode..."
    exec "$(dirname "$0")/start_all_venv.sh"
fi

echo "🐍 [0/6] Activating Conda environment: $ENV_NAME..."
# 注意：根据你的系统，这里可能需要调整 source 的路径
# 如果报错 source not found，尝试直接用 conda run 或确保在 bash 下运行
CONDA_BASE=$(conda info --base)
source "$CONDA_BASE/etc/profile.d/conda.sh"
conda activate $ENV_NAME

if [ "$CONDA_DEFAULT_ENV" != "$ENV_NAME" ]; then
    echo "❌ Error: Failed to activate conda environment."
    exit 1
fi
echo "   ✅ Environment activated."


# --- 1. 强力清理 (Kill进程 + 清空Redis) ---
echo "🧹 [1/6] Deep Cleaning (Killing old processes)..."

# 1.1 杀掉旧进程 (Celery, Flower, Flask/Python)
# 使用 -9 强制杀死，防止卡死
pkill -9 -f "celery" 2>/dev/null
pkill -9 -f "flower" 2>/dev/null
# 杀掉占用 5000 端口的 Flask 进程
if command -v fuser &> /dev/null; then
    fuser -k -9 5000/tcp 2>/dev/null
fi

echo "   ✅ Old processes killed."

# --- 2. 启动/检查 Redis ---
echo "🟢 [2/6] Checking Redis Service..."
if ! redis-cli ping > /dev/null 2>&1; then
    echo "   🔄 Starting Redis server..."
    sudo service redis-server start
    sleep 2
fi

if [ "$FLUSH_REDIS_ON_START" = "true" ]; then
    echo "🔥 [3/6] Flushing Redis (Deleting ALL old tasks)..."
    redis-cli FLUSHALL > /dev/null 2>&1
    echo "   ✅ Redis memory cleared."
else
    echo "ℹ️ [3/6] Skip Redis FLUSHALL (set FLUSH_REDIS_ON_START=true to enable)."
fi


# --- 3. Durable BioLab runner ---
mkdir -p instance logs
EXISTING_RUNNER_PID="$(pgrep -o -f "backend.services.biolab.worker.worker_task_runner_service" || true)"
if [ -n "$EXISTING_RUNNER_PID" ]; then
    echo "🟢 [4/7] Reusing durable BioLab runner (PID: $EXISTING_RUNNER_PID)."
else
    echo "🟢 [4/7] Starting durable BioLab task runner..."
    python -m backend.services.biolab.worker.worker_task_runner_service > logs/biolab-runner.log 2>&1 &
    RUNNER_PID=$!
    echo "   ✅ BioLab runner started (PID: $RUNNER_PID, Log: logs/biolab-runner.log)"
fi


# --- 6. 启动前端 ---
start_frontend
trap cleanup_children EXIT INT TERM

# --- 7. 启动 Flask ---
echo "🟢 [7/7] Starting BioGPT Main App..."
echo "   Frontend local URL: http://localhost:$FRONTEND_PORT"
echo "   API backend local URL: http://localhost:5000"
# 直接在前台运行 Flask，这样你可以看到实时日志，按 Ctrl+C 退出
python app.py

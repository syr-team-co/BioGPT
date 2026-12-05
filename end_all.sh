#!/bin/bash

echo "🛑 Stopping Project Dr.Bio..."
FLUSH_REDIS_ON_STOP=${FLUSH_REDIS_ON_STOP:-false}

# --- 1. 杀掉 Flask 主程序 ---
echo "🔌 [1/4] Stopping Flask (app.py)..."
# 匹配命令行中包含 app.py 的进程
pkill -f "app.py"

# --- 2. 杀掉 Celery 和 Flower ---
echo "🔌 [2/4] Stopping Celery Worker & Flower..."
# 匹配所有包含 celery 的进程 (Worker 和 Flower 都会被杀)
pkill -f "celery"
pkill -f "flower"

# --- 3. 端口强制释放 (双重保险) ---
echo "🔌 [3/4] Releasing Ports (5000, 5555)..."
if command -v fuser &> /dev/null; then
    # 杀掉占用 5000 (Flask) 和 5555 (Flower) 端口的进程
    fuser -k 5000/tcp > /dev/null 2>&1
    fuser -k 5555/tcp > /dev/null 2>&1
fi

# --- 4. 清理 Redis (关键步骤) ---
echo "🧹 [4/4] Cleaning Redis..."
if command -v redis-cli &> /dev/null; then
    if [ "$FLUSH_REDIS_ON_STOP" = "true" ]; then
        redis-cli FLUSHALL > /dev/null 2>&1
        echo "   ✅ Redis data flushed (Task Queue Cleared)."
    else
        echo "   ℹ️ Skip Redis FLUSHALL (set FLUSH_REDIS_ON_STOP=true to enable)."
    fi
    
    # 2. (可选) 如果你想连 Redis 服务也完全关掉，请取消下面这行的注释
    # sudo service redis-server stop
else
    echo "   ⚠️ Redis-cli not found, skipping flush."
fi

# --- 5. 最终检查 ---
sleep 1
echo "🔍 Verifying..."
if pgrep -f "celery" > /dev/null || pgrep -f "app.py" > /dev/null; then
    echo "⚠️ Warning: Some processes are stubborn. Force killing..."
    pkill -9 -f "celery"
    pkill -9 -f "app.py"
fi

echo "✅ All services stopped. Bye!"

#!/bin/bash
# ==========================================
# 订单监控系统 - 启动脚本 (start.sh)
# ==========================================

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$APP_DIR/app.pid"
LOG_FILE="$APP_DIR/app.log"

# 智能判断 Python 解释器路径
if [ -f "$APP_DIR/venv/bin/python" ]; then
    PYTHON_BIN="$APP_DIR/venv/bin/python"
elif [ -f "$APP_DIR/.venv/bin/python" ]; then
    PYTHON_BIN="$APP_DIR/.venv/bin/python"
else
    # 动态获取当前环境调用的 python3 绝对路径
    PYTHON_BIN="$(which python3 2>/dev/null || which python)"
fi

echo "ℹ️ 当前使用的 Python 解释器: $PYTHON_BIN"

# 检查是否已经在运行
if [ -f "$PID_FILE" ]; then
    PID=$(cat "$PID_FILE")
    if kill -0 "$PID" 2>/dev/null; then
        echo "⚠️ 订单监控服务已经在运行中, PID: $PID"
        exit 1
    else
        rm -f "$PID_FILE"
    fi
fi

echo "🚀 正在启动订单监控服务..."
cd "$APP_DIR" || exit 1
nohup $PYTHON_BIN main.py > "$LOG_FILE" 2>&1 &
NEW_PID=$!

echo $NEW_PID > "$PID_FILE"
sleep 2

# 验证进程状态
if kill -0 "$NEW_PID" 2>/dev/null; then
    echo "✅ 服务启动成功! PID: $NEW_PID"
    echo "📋 运行日志文件: $LOG_FILE"
    echo "🌐 访问地址: http://$(hostname -I 2>/dev/null | awk '{print $1}'):8000"
else
    echo "❌ 服务启动失败，请检查日志: $LOG_FILE"
    cat "$LOG_FILE" | tail -n 20
fi

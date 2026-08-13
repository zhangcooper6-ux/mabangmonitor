#!/bin/bash
# ==========================================
# 订单监控系统 - 停止脚本 (stop.sh)
# ==========================================

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$APP_DIR/app.pid"

if [ ! -f "$PID_FILE" ]; then
    echo "ℹ️ 未找到 PID 文件，尝试按进程名查找..."
    PIDS=$(pgrep -f "python.*main.py")
    if [ -z "$PIDS" ]; then
        echo "⚠️ 订单监控服务未运行。"
        exit 0
    fi
else
    PIDS=$(cat "$PID_FILE")
fi

echo "🛑 正在停止订单监控服务 (PID: $PIDS)..."
kill $PIDS 2>/dev/null

# 等待 5 秒平滑退出
TIMEOUT=5
while [ $TIMEOUT -gt 0 ]; do
    if ! kill -0 $PIDS 2>/dev/null; then
        echo "✅ 服务已成功停止。"
        rm -f "$PID_FILE"
        exit 0
    fi
    sleep 1
    let TIMEOUT=TIMEOUT-1
done

# 如果超时未退出，强制杀掉进程
echo "⚠️ 进程未在规定时间内退出，执行强制杀死 (kill -9)..."
kill -9 $PIDS 2>/dev/null
rm -f "$PID_FILE"
echo "✅ 服务已被强制停止。"

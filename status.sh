#!/bin/bash
# ==========================================
# 订单监控系统 - 查看状态脚本 (status.sh)
# ==========================================

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$APP_DIR/app.pid"
LOG_FILE="$APP_DIR/app.log"

if [ -f "$PID_FILE" ] && kill -0 $(cat "$PID_FILE") 2>/dev/null; then
    echo "✅ 服务运行中，PID: $(cat "$PID_FILE")"
else
    echo "❌ 服务未运行。"
fi

echo "----------------------------------------"
echo "📄 最近 10 条日志记录 ($LOG_FILE):"
if [ -f "$LOG_FILE" ]; then
    tail -n 10 "$LOG_FILE"
else
    echo "未找到日志文件。"
fi

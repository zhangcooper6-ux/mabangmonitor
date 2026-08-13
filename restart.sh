#!/bin/bash
# ==========================================
# 订单监控系统 - 重启脚本 (restart.sh)
# ==========================================

APP_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "🔄 正在重启订单监控服务..."
bash "$APP_DIR/stop.sh"
sleep 2
bash "$APP_DIR/start.sh"

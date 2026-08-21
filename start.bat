@echo off
chcp 65001 >nul
title 马帮订单监控服务
cd /d "%~dp0"
echo 🚀 正在启动订单监控服务...
D:\Python310\python.exe main.py
pause

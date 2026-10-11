@echo off
chcp 65001 >nul
title 马帮订单监控服务
cd /d "%~dp0"
echo 🚀 正在启动订单监控服务...
if exist "%~dp0venv\Scripts\python.exe" (
    "%~dp0venv\Scripts\python.exe" main.py
) else (
    D:\Python310\python.exe main.py
)
pause

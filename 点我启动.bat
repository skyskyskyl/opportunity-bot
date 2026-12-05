@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if %errorlevel%==0 (
  set PYCMD=python
) else (
  where py >nul 2>nul
  if %errorlevel%==0 (
    set PYCMD=py -3
  ) else (
    echo ========================================================
    echo 未检测到 Python 3，请先前往 https://www.python.org/downloads/ 下载安装。
    echo 安装时请勾选 "Add Python to PATH"，完成后再次双击本文件。
    echo ========================================================
    pause
    exit /b 1
  )
)

echo 正在启动大学机会追踪助手，浏览器将自动打开...
%PYCMD% tracker.py serve --port 8765 --open
if %errorlevel% neq 0 (
  echo 程序异常退出，请查看上方提示信息。
  pause
)

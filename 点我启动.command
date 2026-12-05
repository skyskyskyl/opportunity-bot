#!/bin/bash
# 双击即可启动「大学机会追踪助手」并自动打开浏览器

cd "$(dirname "$0")" || exit 1

if ! command -v python3 >/dev/null 2>&1; then
  echo "========================================================"
  echo "未检测到 Python 3，请先前往 https://www.python.org/downloads/ 下载安装。"
  echo "安装完成后，再次双击本文件即可使用。"
  echo "========================================================"
  read -r -p "按回车键关闭窗口..."
  exit 1
fi

echo "正在启动大学机会追踪助手，浏览器将自动打开..."
python3 tracker.py serve --port 8765 --open
EXIT_CODE=$?

if [ "$EXIT_CODE" -ne 0 ]; then
  echo "程序异常退出（错误码: $EXIT_CODE）。"
  read -r -p "按回车键关闭窗口..."
fi

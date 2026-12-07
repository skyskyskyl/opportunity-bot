@echo off
setlocal EnableExtensions
chcp 65001 >nul 2>&1
pushd "%~dp0"

set "PYCMD="

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PYCMD=py -3"
  goto :found_python
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PYCMD=python"
  goto :found_python
)

python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PYCMD=python3"
  goto :found_python
)

echo ============================================================
echo [Error] Python 3.9+ not found.
echo 未检测到 Python 3.9 及以上版本。
echo.
echo Please install Python from: https://www.python.org/downloads/
echo Check "Add python.exe to PATH" during installation, then try again.
echo 请前往上方网址下载安装 Python，安装时务必勾选 "Add python.exe to PATH"。
echo ============================================================
pause
popd
exit /b 1

:found_python
echo Starting OpportunityBot... Browser will open automatically.
echo 正在启动 OpportunityBot，浏览器将自动打开...
%PYCMD% tracker.py serve --port 8765 --open
if errorlevel 1 (
  echo.
  echo [Error] OpportunityBot exited with an error. See details above.
  echo 程序异常退出，请查看上方提示信息。
  pause
)

popd
endlocal

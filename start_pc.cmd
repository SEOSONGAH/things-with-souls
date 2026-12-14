@echo off
setlocal
chcp 65001 >nul
title Things with Souls
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PY=%~dp0projection_system\.venv-gemini\Scripts\python.exe"
if not exist "%PY%" (
  echo Python environment missing. Run projection_system\setup_windows.cmd first.
  pause
  exit /b 1
)
"%PY%" -X utf8 -u "%~dp0pc_start.py" %*
if errorlevel 1 (
  pause
  exit /b 1
)
exit /b 0

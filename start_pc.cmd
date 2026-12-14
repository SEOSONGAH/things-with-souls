@echo off
setlocal
chcp 65001 >nul
title Things with Souls
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if exist "%~dp0projection_system\.runtime\orbbec-2.0.15\" set "PYTHONPATH=%~dp0projection_system\.runtime\orbbec-2.0.15"
set "PY=%~dp0projection_system\.venv-gemini\Scripts\python.exe"
if not exist "%PY%" (
  echo Python environment missing. Run setup_pc.cmd first.
  pause
  exit /b 1
)
"%PY%" -X utf8 -u "%~dp0pc_start.py" %*
if errorlevel 1 (
  pause
  exit /b 1
)
exit /b 0

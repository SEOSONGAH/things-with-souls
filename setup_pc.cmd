@echo off
setlocal
chcp 65001 >nul
title Things with Souls - PC setup
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONPATH="
set "PY=%~dp0projection_system\.venv-gemini\Scripts\python.exe"
echo Installing and checking the Windows environment and recognition models...
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0projection_system\gemini_surface_probe\setup.ps1" -ScenarioPC %*
if not "%ERRORLEVEL%"=="0" goto failed
echo Preparing the scenario project, video frames and audio...
set "PYTHONPATH=%~dp0projection_system\.runtime\orbbec-2.0.15"
"%PY%" -X utf8 -u "%~dp0scenario_setup_pc.py"
if not "%ERRORLEVEL%"=="0" goto failed
echo Setup complete. Run start_pc.cmd or use start_pc.cmd --no-pi for rehearsal.
pause
exit /b 0

:failed
echo Setup failed. Check the error above before running setup_pc.cmd again.
pause
exit /b 1

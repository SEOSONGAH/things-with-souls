@echo off
setlocal
set "PYTHONUTF8=1"
set "PC_PROFILE="
if exist "%~dp0.runtime\orbbec-2.0.15\" (
    set "PC_PROFILE=--scenario-pc"
    set "PYTHONPATH="
)
set "PROJECTION_PYTHON=%~dp0.venv-gemini\Scripts\python.exe"
if not exist "%PROJECTION_PYTHON%" (
    echo Environment missing. Run setup_windows.cmd first.
    pause
    exit /b 1
)
"%PROJECTION_PYTHON%" -X utf8 "%~dp0doctor_windows.py" %PC_PROFILE% %*
set "PROJECTION_EXIT_CODE=%ERRORLEVEL%"
pause
exit /b %PROJECTION_EXIT_CODE%

@echo off
setlocal
set "PYTHONUTF8=1"
set "PROJECTION_PYTHON=%~dp0.venv-gemini\Scripts\python.exe"
if not exist "%PROJECTION_PYTHON%" (
    echo Environment missing. Run setup_windows.cmd first.
    pause
    exit /b 1
)
"%PROJECTION_PYTHON%" -X utf8 "%~dp0doctor_windows.py" %*
set "PROJECTION_EXIT_CODE=%ERRORLEVEL%"
pause
exit /b %PROJECTION_EXIT_CODE%

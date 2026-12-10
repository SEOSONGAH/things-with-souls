@echo off
setlocal
set "PROBE_PYTHON=%~dp0..\.venv-gemini\Scripts\python.exe"
if not exist "%PROBE_PYTHON%" (
    echo Environment missing. Run setup.ps1 first.
    pause
    exit /b 1
)
"%PROBE_PYTHON%" "%~dp0projection_calibrate.py" %*
set "PROBE_EXIT_CODE=%ERRORLEVEL%"
if not "%PROBE_EXIT_CODE%"=="0" pause
exit /b %PROBE_EXIT_CODE%

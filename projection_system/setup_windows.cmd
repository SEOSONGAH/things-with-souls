@echo off
setlocal
set "PYTHONUTF8=1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0gemini_surface_probe\setup.ps1" %*
set "PROJECTION_EXIT_CODE=%ERRORLEVEL%"
if not "%PROJECTION_EXIT_CODE%"=="0" pause
exit /b %PROJECTION_EXIT_CODE%

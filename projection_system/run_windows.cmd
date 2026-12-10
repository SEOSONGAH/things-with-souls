@echo off
setlocal
set "PYTHONUTF8=1"
call "%~dp0gemini_surface_probe\run_scenario_console.cmd" %*
exit /b %ERRORLEVEL%

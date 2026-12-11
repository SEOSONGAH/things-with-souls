@echo off
chcp 65001 >nul
title Getting in Touch 로봇 서버
cd /d "%~dp0"

rem 더블클릭하면 서버가 켜지고 PC 화면(시뮬레이터)이 브라우저로 열려요. 이 창을 닫으면 꺼져요.
rem 파이 주소가 바뀌면 아래 PI 값을 고치세요.
set "PI=http://192.168.0.115:8000"
set "PORT=8090"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY (
  echo  [!] 파이썬이 없어요. https://www.python.org/downloads/ 에서 설치하고 "Add python.exe to PATH" 를 체크하세요.
  pause
  exit /b 1
)
echo  처음 실행 때 Windows 방화벽 창이 뜨면 "개인 네트워크" 허용을 눌러주세요. (태블릿 접속에 필요)
echo.
%PY% server.py --port %PORT% --pi %PI% %*
pause

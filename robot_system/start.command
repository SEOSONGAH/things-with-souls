#!/bin/bash
# 맥: 이 파일을 더블클릭하면 서버가 켜지고 브라우저가 열려요.
cd "$(dirname "$0")"
if ! /usr/bin/xcrun --find python3 >/dev/null 2>&1 && ! command -v python3 >/dev/null 2>&1; then
  echo "파이썬3가 없어요. 터미널에서 xcode-select --install 을 실행해 설치한 뒤 다시 열어 주세요."; read -r; exit 1
fi
exec python3 server.py "$@"

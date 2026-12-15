#!/bin/bash
# 맥에서 보조 화면(수동 제어 + 인식 결과 + 음성 입력)을 연다. 시연 PC 는 start_pc.cmd --lan 으로 켜 둔다.
cd "$(dirname "$0")"
printf "시연 PC 주소를 입력하고 Enter (예: 192.168.0.12): "
read IP
[ -z "$IP" ] && { echo "주소가 없어요."; exit 1; }
PY=""
for c in "$HOME/Documents/interaction/face-emotion/.venv/bin/python" "$(command -v python3)"; do
  if [ -n "$c" ] && [ -x "$c" ] && "$c" -c "" 2>/dev/null; then PY="$c"; break; fi
done
[ -z "$PY" ] && { echo "파이썬을 찾지 못했어요. 대신 Chrome 에서 http://$IP:8090/remote.html 을 여세요 (음성 입력은 안 되고 직접 입력은 돼요)."; exit 1; }
( sleep 1; open -na "Google Chrome" --args --new-window "http://localhost:8091/remote.html" ) &
exec "$PY" robot_system/remote_proxy.py "$IP"

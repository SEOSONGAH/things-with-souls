# 로봇 시뮬레이터 + 테이블 투사 작업실 같이 쓰기 (Windows)

시뮬레이터에서 영상(시나리오·표정) 버튼을 누르면 서보가 그 사물 쪽으로 돌고,
**투사 작업실(projection_system)이 보정해 둔 위치·외곽선 그대로** 그 사물에 우리 영상과 소리가 나갑니다.
평소엔 사물마다 기본 깜박임 눈이 반복되고, 시나리오 1 탭에서는 화분 눈이 꺼집니다.

## 처음 한 번
1. Windows x64용 **Python 3.12** 설치 ("Add python.exe to PATH" 체크).
2. `projection_system\setup_windows.cmd` 실행 (투사 작업실 패키지·모델, 약 2~3GB).
   - 설치 스크립트가 "Python 3.12 아님"으로 멈추면 PowerShell에서:
     `py -3.12 -m venv projection_system\.venv-gemini` 후 다시 실행.

## 실행 순서
1. **`projection_system\run_windows.cmd`** → 투사 작업실. 1 배치 → 2 위치 보정 → 3 사물 인식·앞면 보정(P) → 4 역할 연결 → 5 "실제 사물에 투사" 체크.
   - 이 창은 쇼 중에 끄지 마세요. 사물 선택·역할 연결은 저장되지 않습니다.
2. **`robot_system\start.bat`** → 로봇 서버 + 시뮬레이터(브라우저). 파이(`git-pi.local`)는 자동으로 찾습니다. 같은 Wi-Fi여야 해요.
3. 시뮬레이터에서 사물을 고르고 오른쪽 시나리오 파일/왼쪽 표정 탭을 누르면 재생됩니다.
   - 우리 빔프 출력 창(projector.html)은 열지 않습니다. 출력은 투사 작업실이 담당합니다.

## 연결 구조
- `robot_system/server.py` → UDP `127.0.0.1:7010` → `projection_system/gemini_surface_probe/robot_bridge.py`
  (`scenario_console.py` 에 두 줄로 연결). 파란 배경(#3c7efe)은 검정으로 빼고, 소리는 pygame으로 재생.
- 서보 각도 범위 ±70° (파이 tumbler 500~2500µs). 정면 보정(trim)이 크면 한쪽이 덜 돕니다.

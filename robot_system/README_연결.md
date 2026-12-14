# 로봇 시뮬레이터 + 테이블 투사 작업실 같이 쓰기 (Windows)

시뮬레이터에서 영상(시나리오·표정) 버튼을 누르면 서보가 그 사물 쪽으로 돌고,
**투사 작업실(projection_system)이 보정해 둔 위치·외곽선 그대로** 그 사물에 우리 영상과 소리가 나갑니다.
평소엔 사물마다 기본 깜박임 눈이 반복됩니다. 시나리오 1에서 화분은 첫 화분 영상을 재생하면 대기 표정이 켜집니다.

## 처음 한 번
1. Windows x64용 **Python 3.12** 설치 ("Add python.exe to PATH" 체크).
2. `projection_system\setup_windows.cmd` 실행 (투사 작업실 패키지·모델, 약 2~3GB).
   - 설치 스크립트가 "Python 3.12 아님"으로 멈추면 PowerShell에서:
     `py -3.12 -m venv projection_system\.venv-gemini` 후 다시 실행.
3. 저장소 최상위 폴더에서 PowerShell을 엽니다. 12월 13일 버전의 흰 테두리 영상에는 음성 트랙이 없습니다. 기존 음성을 함께 쓰려면 아래 명령으로 별도 폴더에 재생용 파일을 만드세요. 이미 음성을 합친 PC에서는 이 단계를 건너뜁니다.

```powershell
& .\projection_system\.venv-gemini\Scripts\python.exe -X utf8 .\robot_system\tools\prepare_1213_media.py ..\ready-1213
```

   Git 기록에 `a695bf2`와 `898f729`가 모두 있어야 합니다. 변환 도구는 33개 영상의 기존 음성과 S1-4 캘린더의 작업실 음성을 새 영상에 합치고, 새 깜박임 영상에서 기본 표정 4개를 추출합니다. 결과를 확인한 뒤 기존 영상을 백업하고 `ready-1213` 폴더의 내용을 하위 폴더 구조 그대로 `robot_system\videos`에 복사합니다. 도깨비불은 기존 파일을 유지합니다.

4. 아래 명령으로 프레임과 음성을 미리 준비합니다. 파일을 교체했을 때도 다시 실행하세요. 재생 중에는 배경색을 제거하지 않습니다.

```powershell
& .\projection_system\.venv-gemini\Scripts\python.exe -X utf8 .\projection_system\gemini_surface_probe\prepare_robot_frames.py
```

## Windows 통합 실행

저장소 최상위의 **start_pc.cmd**를 실행하면 작업실과 시뮬레이터가 함께 열립니다. 이때 아래의 개별 실행 파일은 열지 않습니다. 작업실을 닫으면 로컬 서버도 종료됩니다.

- 기본값은 PC에서만 접속하는 `http://127.0.0.1:8090/`입니다. [홈 화면](http://127.0.0.1:8090/home.html)에서 작업실과 파이 상태를 확인합니다. 파이는 같은 네트워크의 `git-pi.local`에서 찾습니다. 수동 지정은 `--pi <IPv4 주소>`, 연결 해제는 `--no-pi`입니다.
- 새 시뮬레이터는 화면만 모드로 시작합니다. **사물 쪽으로 돌린 뒤 재생**이나 사물 보정을 사용하면 실제 스피커가 회전할 수 있습니다. `--lan`은 신뢰하는 네트워크에서 태블릿이 필요할 때만 사용합니다.
- 음성은 PC의 기본 출력 장치를 사용합니다. 파이 연결은 서보 제어와 카메라 중계에 사용합니다.
- 이전 배치라면 **저장된 위치 보정으로 확인**을 선택합니다. 카메라에서 사물을 다시 인식하고 P를 누른 뒤 **4. 역할 연결**에서 각 사물을 연결하고 **역할별 모양 다시 확인**으로 저장된 보정을 확인합니다. 실물 위치를 확인한 뒤 **역할·보정 확인 완료 → 재생**을 누르고 **실제 사물에 투사**를 켭니다.

## 두 프로그램을 따로 실행할 때
1. **`projection_system\run_windows.cmd`** → 투사 작업실. 1 배치 → 2 위치 보정 → 3 사물 인식·앞면 보정(P) → 4 역할 연결 → 5 "실제 사물에 투사" 체크.
   - 이 창은 쇼 중에 끄지 마세요. 사물 선택·역할 연결은 저장되지 않습니다.
2. **`robot_system\start.bat`** → 로봇 서버 + 시뮬레이터(브라우저). 파이(`git-pi.local`)는 자동으로 찾습니다. 같은 Wi-Fi여야 해요.
3. 시뮬레이터에서 사물을 고르고 오른쪽 시나리오 파일/왼쪽 표정 탭을 누르면 재생됩니다.
   - 우리 빔프 출력 창(projector.html)은 열지 않습니다. 출력은 투사 작업실이 담당합니다.

## 연결 구조
- `robot_system/server.py` → UDP `127.0.0.1:7010` → `projection_system/gemini_surface_probe/robot_bridge.py`
  (`scenario_console.py`에서 연결). 준비한 프레임을 읽고 소리는 pygame으로 재생합니다.
- 서보 각도 범위 ±70° (파이 tumbler 500~2500µs). 정면 보정(trim)이 크면 한쪽이 덜 돕니다.

## 브라우저 단독 출력 시

기존 `projector_legacy.html`을 따로 사용하는 경우 아래 명령을 한 번 실행한 뒤 출력 탭을 새로고침하세요. 투사 작업실로 출력할 때는 이 단계가 필요 없습니다.

```powershell
& .\projection_system\.venv-gemini\Scripts\python.exe -X utf8 .\robot_system\tools\prepare_web_media.py
```

구버전 파란 배경 자료 37개의 파일명과 SHA-256이 `tools/blue_assets.json`과 일치하는 경우에만 검정 배경 사본을 `.web_media`에 만듭니다. 원본은 보존합니다. MP4 사본은 원본의 1920×1920 해상도, 초당 24프레임과 AAC 음성을 유지합니다.

서버는 사본이 없거나 원본의 크기 또는 수정 시각이 바뀌면 원본을 그대로 보냅니다. 교체 영상은 투사용 배경으로 미리 준비하세요. 배포본을 복원했다면 위 명령을 다시 실행하면 됩니다. 출력 중에는 배경색을 제거하지 않으며 원근 보정과 깊이 외곽선 마스크는 유지됩니다.

> 이전 RGB-D 실험 도구 안내입니다. 아래의 과거 run_camera.cmd / run_demo.cmd 안내 대신, 프로젝트 루트에서 .venv-gemini\Scripts\python.exe gemini_surface_probe/depth_probe.py 를 실행하세요. 현재 기본 실행 파일은 RGB 후보 도구입니다.

# Gemini 2 표면 클릭 프로토타입

Gemini 2 컬러 영상에서 표면을 클릭하면 해당 RGB-D 프레임을 고정하고 **클릭한 점의 3D 좌표, 주변 표면의 법선, 국소 평면 적합 상태**를 표시합니다. 텀블러·박스·책에서 실제 표면 측정이 가능한지 확인하기 위한 첫 단계입니다.

현재 버전은 카메라 기준 측정 도구입니다. 청취 위치 등록, 스피커 기준 좌표 교정, 조준점 자동 추천 및 G-19 회전 제어는 아직 포함하지 않습니다. 사물 분류나 추적도 수행하지 않으므로 카메라에 보이는 배경을 클릭하면 배경 표면을 측정합니다.

## 이 PC에서 바로 실행

프로젝트 상위 폴더의 `.venv-gemini`에 실행 환경을 준비했습니다. 기존 `.venv-tts` 패키지는 변경하지 않았습니다.

- 카메라 없이 화면 확인: **`run_demo.cmd` 더블클릭**
- Gemini 2 연결 후 측정: **`run_camera.cmd` 더블클릭**

PowerShell에서는 프로젝트 루트에서 다음과 같이 실행합니다.

```powershell
.\gemini_surface_probe\run_demo.cmd
.\gemini_surface_probe\run_camera.cmd
```

데모 화면에는 `SYNTHETIC DEMO`가 표시됩니다. 데모의 좌표와 잔차는 합성 데이터이며 Gemini 2의 실측 성능이 아닙니다.

## 카메라 연결

1. Gemini 2를 **데이터 전송 가능한 USB 3 케이블**로 PC의 USB 3 포트에 직접 연결합니다. 최초 확인 때는 허브를 피합니다.
2. 카메라를 별도 받침에 고정하고 텀블러의 앞면·옆면이 보이게 놓습니다. G-19를 손으로 돌려도 카메라가 움직이지 않도록 합니다.
3. 처음에는 카메라–사물 거리를 약 0.5–1m로 잡아 실제 깊이 품질을 확인합니다. 이는 시험 시작값이며 센서 정밀도를 보장하는 거리 범위가 아닙니다. 스피커–사물 거리와 별도로 기록합니다.
4. 필요하면 [Orbbec SDK 공식 배포](https://github.com/orbbec/OrbbecSDK_v2/releases)의 Orbbec Viewer로 컬러·깊이 스트림을 확인합니다. **Viewer와 다른 카메라 앱을 종료한 뒤** 이 프로그램을 실행합니다.
5. 장치 인식만 확인하려면 아래 명령을 실행합니다.

```powershell
.\gemini_surface_probe\run_camera.cmd --list-devices
```

목록에 Gemini 2가 나타나면 다음을 실행합니다.

```powershell
.\gemini_surface_probe\run_camera.cmd
```

여러 대가 있다면 `--device-index 1`처럼 목록의 번호를 지정합니다. SDK·펌웨어 호환성은 [공식 지원 목록](https://github.com/orbbec/OrbbecSDK_v2#supported-devices)을 확인합니다. 이 프로그램은 펌웨어나 전역 드라이버를 자동 변경하지 않습니다.

## 화면 조작

| 조작 | 동작 |
|---|---|
| 영상 왼쪽 클릭 | 표시 중인 프레임을 고정하고 클릭한 표면 측정 |
| 고정 화면에서 다른 곳 클릭 | 같은 프레임의 다른 표면 측정 |
| `Space` | 정지 / 실시간 영상 재개. 재개하면 이전 선택 해제 |
| `[` / `]` | 주변 표면 계산 반경 감소 / 증가 |
| `D` | RGB / 깊이 색상 표시 전환. 색상 범위는 0.2–2.0m이며 측정 범위를 자르는 기능이 아님 |
| `S` | 현재 측정과 이미지·깊이·점군 저장 |
| `C` | 선택 해제 |
| `Q` / `Esc` | 종료 |

화면 문자열은 Windows 글꼴 설치에 의존하지 않도록 영어로 표시합니다.

- `X, Y, Z`: **컬러 카메라 광학 좌표계 기준 미터**. X는 영상 오른쪽, Y는 아래쪽, Z는 카메라 앞쪽입니다. Z는 광축 방향 깊이이며 카메라와 점 사이의 직선거리와 다릅니다.
- `n`: 표면에 수직인 길이 1의 벡터입니다. 부호는 카메라를 향하도록 통일했습니다. 사물의 물리적인 안쪽·바깥쪽을 판별한 결과는 아닙니다.
- 노란 화살표: 표면에서 법선 방향으로 6cm 떨어진 점을 영상에 투영한 표시입니다. 카메라 방향과 겹치면 짧아지므로 원으로 표시될 수 있습니다. 옆의 숫자 벡터를 함께 확인합니다.
- 초록 점: 법선 계산에 사용한 주변 3D 표본입니다. 노란 사각형은 후보 패치 범위입니다.
- `FIT ACCEPTED`: 설정한 기하 조건을 만족하는 국소 평면 근사입니다. 측정 정확도나 실제 물체 표면임을 보증하지 않습니다.
- `FIT REJECTED`: 결측·경계·잡음·곡률 등으로 법선 계산이 불안정합니다. 클릭한 깊이가 유효하면 XYZ만 표시할 수 있습니다.
- `Local plane RMS`: 주변 점과 추정 평면 사이의 잔차입니다. **센서의 절대 거리 오차나 법선 신뢰 확률이 아닙니다.**

## 텀블러로 첫 확인

1. 책 또는 무광 박스의 넓은 면 중앙을 클릭하고, XYZ와 법선이 나오는지 확인합니다.
2. 영상 재개 → 정지 → 같은 영역 클릭을 여러 번 반복해 수치 변동을 확인합니다. 정지한 한 프레임을 반복 계산하는 것은 반복 측정이 아닙니다.
3. 텀블러 중앙과 좌우 곡면을 클릭해 법선 변화가 나타나는지 봅니다.
4. 곡률 때문에 거부되면 `[`로 패치 반경을 줄여 비교합니다. 너무 줄이면 점 수 부족과 잡음의 영향이 커집니다.
5. 성공했던 음향 실험 배치에서 중앙·좌·우 측정을 각각 저장합니다. 이 단계에서는 법선이 좋아 보이는 지점이 음향적으로도 좋은 지점이라고 단정하지 않습니다.

**투명하거나 반짝이는 표면의 잘못된 깊이는 국소 평면 검사도 통과할 수 있습니다.** 빈 구멍만 문제가 아니라 배경 깊이가 물체 표면처럼 잡히는 경우가 있습니다. RGB·깊이 표시와 실제 거리를 함께 확인하고, 실패를 숨기기 위해 표면에 종이나 도료를 붙이지 않습니다.

## 저장 파일

`S`를 누르면 `gemini_surface_probe/captures/날짜_시간/`에 다음 파일을 저장합니다.

| 파일 | 내용 |
|---|---|
| `measurement.json` | 클릭 픽셀, XYZ, 법선, 상태·거부 사유, 계산 설정, 카메라 프로파일·교정 정보·프레임 시각 |
| `frame.npz` | 표시 프레임의 `color_bgr`, `depth_m`, `points_m`. 단위는 m, 무효 XYZ는 NaN |
| `color.png` | 해당 컬러 영상 |
| `overlay.png` | 좌표·법선·품질 상태가 포함된 화면 |

저장된 영상과 XYZ는 동일한 고정 프레임에서 나옵니다. `depth_m`은 RGB 좌표로 정렬한 점군의 Z값입니다. D2C 정렬은 재표본화를 포함하므로 원본 깊이 센서의 픽셀 배열과 같지 않습니다. 추가 공간·시간 평활화나 별도 구멍 채우기 필터는 사용하지 않습니다. 파일은 이 PC에만 저장합니다.

## 새 PC 또는 환경 재설치

검증 환경은 Windows x64, Python **3.12.16**, `pyorbbecsdk2 2.1.3`(내부 SDK 2.10.6), NumPy 2.5.5, OpenCV 4.14.0.94입니다. 설치 버전은 `requirements.txt`에 고정했습니다.

Python 3.12 64비트가 없다면 [Python 공식 Windows 배포](https://www.python.org/downloads/windows/)에서 설치합니다. 프로젝트 루트에서 다음을 실행합니다.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\gemini_surface_probe\setup.ps1
```

이 명령의 실행 정책 설정은 해당 PowerShell 프로세스에만 적용됩니다. 전역 실행 정책을 바꾸지 않습니다. 설치 스크립트는 프로젝트 루트에 `.venv-gemini`를 만들고 그 안에만 패키지를 설치합니다. 기존 TTS 인터프리터가 있으면 새 환경을 만드는 데만 사용할 수 있습니다.

Python 위치를 직접 지정할 수도 있습니다.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\gemini_surface_probe\setup.ps1 -PythonExe "C:\실제\Python312\python.exe"
```

`C:\실제\Python312\python.exe`는 설치된 Python 경로로 바꿉니다. Codex 번들 인터프리터를 기반으로 만든 환경은 앱 업데이트로 기반 경로가 사라질 수 있으므로, 그 경우 기존 `.venv-gemini`를 다른 이름으로 보관하고 독립 설치한 Python 3.12를 지정해 새 환경을 만듭니다.

## 문제 해결

| 증상 | 확인할 항목 |
|---|---|
| `No Orbbec camera found` | USB 데이터 케이블·USB 3 포트, 다른 카메라 앱 종료, Viewer에서 장치 인식 여부 |
| 시작 시 프로파일·정렬 오류 | Viewer의 컬러·깊이 스트림, SDK v2와 펌웨어 호환성. 오류 내용을 보존 |
| `DLL load failed` | Python 3.12 x64 여부. 오류가 VC 런타임을 가리키면 [Microsoft 공식 VC++ x64 재배포 패키지](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist) 확인 |
| `No new frame` 또는 10초 후 종료 | 케이블 접촉·USB 대역폭·다른 카메라 앱 점유. `--fps 15`로 재시험 가능 |
| XYZ가 없거나 `FIT REJECTED` | 물체 안쪽의 넓은 면 클릭, `D`로 결측 확인, 패치 반경 조절 |
| 투명 텀블러 뒤 벽의 깊이가 나옴 | 현재 센서 관측으로 표면을 확정할 수 없음. 이 결과를 올바른 표면으로 사용하지 않기 |
| 창은 있지만 클릭해도 측정 안 됨 | 오른쪽 정보 패널이 아니라 왼쪽 RGB/깊이 영상 클릭 |

## 검증 명령과 범위

```powershell
& .\.venv-gemini\Scripts\python.exe -m unittest discover -s gemini_surface_probe/tests -v
& .\.venv-gemini\Scripts\python.exe gemini_surface_probe/depth_probe.py --demo --headless --pixel 170 280 --output gemini_surface_probe/validation
```

테스트는 알려진 평면 법선·곡면, 결측·경계·혼합 표면, 화면 축소 클릭 매핑, 한글 경로의 저장·복원, SDK 네이티브 합성 프레임의 깊이 단위·왜곡·D2C 정렬을 검증합니다. **합성 데이터 검증과 실제 Gemini 2 스트리밍 검증은 별개입니다.**

2026-12-05 실물 연결에서 USB 3.0, 펌웨어 1.4.92, 컬러 640×480 / 깊이 640×400, 각 30fps 프로파일의 수신을 확인했습니다. 실제 제품명 `Orbbec Gemini2`와 공백이 있는 이름을 모두 허용하도록 수정했습니다. 시작 직후 과다 노출된 컬러 프레임이 관찰되어 초기 30개 RGB-D 프레임을 제외합니다. 이것은 보통 30fps에서 약 1초이며, 모든 조명 조건에서의 노출 안정화를 보장하지는 않습니다.

Codex의 제한된 실행 환경에서는 USB 접근 오류 때문에 연결된 카메라가 없는 것처럼 나타날 수 있습니다. 일반 Windows 환경에서 같은 SDK 조회로 장치가 확인되었습니다. 이 현상 자체가 프로그램 실행에 관리자 권한이 필요하다는 뜻은 아닙니다.

고정 배치의 반복 측정은 GUI를 종료한 뒤 다음과 같이 실행할 수 있습니다. `--pixel` 좌표는 640×480 컬러 영상 기준이며 현재 사물이 보이는 픽셀로 바꿔야 합니다.

```powershell
& .\.venv-gemini\Scripts\python.exe gemini_surface_probe/check_live.py --pixel 341 203 --pixel 360 203 --pixel 380 203 --frames 40
```

결과는 `hardware_validation/repeat_.../report.json`과 첫·마지막 컬러 영상, 측정 오버레이로 저장됩니다. 고정 픽셀의 XYZ 변동과 법선 방향 변동, 계산 성공 비율을 기록합니다. 카메라나 물체가 움직이면 서로 다른 표면을 측정하게 됩니다. 반복성과 픽셀 재투영 오차는 절대 거리·각도 정확도를 증명하지 않습니다.

## 구현 참고

- [Orbbec SDK v2](https://github.com/orbbec/OrbbecSDK_v2)
- [Orbbec Python wrapper / 공식 예제](https://github.com/orbbec/pyorbbecsdk)

클릭 영역의 깊이를 검사하고 연결된 표면만 선택한 뒤 RANSAC과 PCA로 법선을 구합니다. 기본 패치는 반경 12px, 중앙 깊이와의 허용 차이 30mm, 국소 평면 RMS 한계 5mm입니다. 이 값은 초기 탐색 설정이며 Gemini 2의 정확도 사양이 아닙니다. 원통에서 패치 크기를 바꾸면 법선 근사도 달라질 수 있습니다. NumPy로 구현해 첫 버전에서는 Open3D나 사물 인식 모델 설치가 필요하지 않습니다.

# 테이블 투사 시스템 · Windows

> **12월 13일 시나리오 제어 시스템**은 [저장소 최상위의 설치 안내](../README.md)를 따라 `setup_pc.cmd`와 `start_pc.cmd`를 사용하세요. 아래는 프로젝터 작업실만 따로 설치하는 경우의 안내입니다. 통합 설치에서는 [촬영 보정 설정](../presets/20261213/)을 새 작업 폴더에 한 번 복사합니다.

Orbbec Gemini 2 카메라로 사물과 외곽선을 인식하고, 프로젝터로 외곽선 안쪽에 영상·표정을 표시하는 프로그램입니다. 화분·캘린더·알람시계·텀블러 역할에 콘텐츠를 연결해 세 시나리오를 수동으로 진행합니다. TouchDesigner 없이 실행합니다.

## 처음 사용하는 PC

1. 이 저장소 전체를 다운로드하거나 clone합니다. 이 `projection_system` 폴더 안에서 작업하세요.
2. **Windows x64용 Python 3.12**를 설치합니다. Tcl/Tk와 pip를 포함한 일반 Python 설치가 필요합니다.
3. **`setup_windows.cmd`**를 실행합니다. 이 폴더 전용 가상환경과 패키지, 기본·확장 인식 모델을 준비합니다. 최초 설치에는 인터넷이 필요합니다.
4. **`check_windows.cmd`**로 설치 상태를 확인합니다. 이 검사는 카메라를 점유하거나 실제 빔을 켜지 않습니다.
5. **`run_windows.cmd`**로 통합 작업실을 엽니다.

다른 Python 설치 경로를 사용할 때에는 PowerShell에서 다음과 같이 지정할 수 있습니다.

```powershell
Set-Location C:\work\things-with-souls\projection_system
powershell -NoProfile -ExecutionPolicy Bypass -File .\gemini_surface_probe\setup.ps1 -PythonExe C:\Python312\python.exe
```

정책 우회 옵션은 이 설치 명령 한 번에만 적용하며 PC의 실행 정책을 영구 변경하지 않습니다. 카메라 인식 속도는 PC 사양에 따라 다릅니다. 현재 배포 대상은 Windows x64입니다.

## 장비 연결과 투사

Windows에서 프로젝터를 확장 화면으로 설정하고 카메라를 연결합니다. 삼성 Freestyle을 포함해 Windows가 외부 화면으로 인식하는 프로젝터에서 시험할 수 있습니다. 카메라·사물·빔의 위치가 달라지면 새로 보정하세요.

**1. 배치 → 2. 위치 보정 → 3. 왜곡 확인 → 4. 역할 연결 → 5. 시나리오 재생** 순서로 진행합니다.

- `앞면·위치 보정 · 실시간 카메라`: 앞면 네 점, 빔 네 점, 가로·세로 비율, 원·격자를 조절합니다. 영상과 잘라내는 외곽선에 사물별 보정을 함께 적용합니다.
- `영상 모양·중심 확산 미세조절 (고급)`: 영상 위치·모양과 중심에서 바깥으로 퍼지는 효과를 조절합니다.
- 장비 없이 확인할 때에는 실제 투사를 끄고 `5. 시나리오 재생`에서 리허설합니다.

자세한 버튼 순서는 [시나리오·보정 가이드](gemini_surface_probe/README_scenarios.md)를 참고하세요. 카메라를 사용하는 다른 프로그램은 닫아 주세요.

## 공유 자료와 PC별 설정

| 위치 | 용도 | Git 공유 |
| --- | --- | --- |
| `gemini_surface_probe/scenario_projects/starter/` | 중립 장비 설정, 세 시나리오, 제공 영상 3개·음성 2개 | 포함 |
| `gemini_surface_probe/scenario_projects/default/` | 최초 실행 때 만들어지는 작업용 사본, 해당 PC의 보정·역할 연결·교체 영상 | 제외 |
| `gemini_surface_probe/media/eyes_playback.mp4` | 기존 눈 영상 시험 자료 | 포함 |
| `.venv-gemini/`, `gemini_surface_probe/models/` | 설치 스크립트가 준비하는 실행 환경과 모델 | 제외 |
| 캡처·실험 결과·로그·백업 | 로컬 시험 자료 | 제외 |

처음 기본 프로젝트를 열 때 `starter`를 `default`로 복사합니다. 이미 작업용 프로젝트가 있으면 업데이트할 때 덮어쓰지 않습니다. 저장된 화면 번호·앞면 보정은 그 PC의 배치에만 적용됩니다.

제공 미디어는 상대 경로로 연결했습니다. Downloads 원본, 과거 실물 캡처, 기존 PC의 보정값은 이 배포본에 포함하지 않습니다. 현재 화분 자기소개 장면에는 별도 음성이 제공되지 않아 무음입니다. 나머지 미제공 장면은 임시 표정과 대사로 시험합니다.

새 콘텐츠를 공동 배포하려면 `starter`의 미디어와 프로젝트 연결을 함께 수정하고 검토받으세요. 기존 사용자는 GUI에서 필요한 파일을 가져오거나 새 프로젝트를 만들어 적용합니다. 공유용 변경에 개인 보정값이 섞이지 않도록 [협업 안내](CONTRIBUTING.md)를 확인하세요.

## 개발과 검사

```powershell
.\.venv-gemini\Scripts\python.exe -m unittest discover -s .\gemini_surface_probe\tests -q
.\.venv-gemini\Scripts\python.exe .\doctor_windows.py
```

소스는 `gemini_surface_probe` 안에 있습니다. 설치와 실행 경로는 이 폴더를 기준으로 계산하므로 다른 위치로 clone해 사용할 수 있습니다. 설치 오류가 나면 명령창의 오류를 확인하고 네트워크·Python 버전·패키지 설치 상태를 먼저 점검하세요.

자동 검사는 영상 변환·마스크 제한·설정 저장·시나리오 흐름을 검증합니다. 실제 장비 연결, 초점, 투사 정렬은 각 PC에서 별도로 확인해야 합니다.

# TouchDesigner 사물 투사 프로토타입

현재 선택한 **사물 하나의 외곽선·구멍·위치**를 Python에서 TouchDesigner로 보내고, 그 영역 안에 청록색 밝기 변화와 움직이는 띠를 그립니다. 텀블러 몸통 모드에서는 손잡이 제외 후 영역을 사용합니다. 인식은 기존 프로그램이 수행하며 TouchDesigner는 카메라를 다시 열지 않습니다.

실제 사물에 맞춰 투사하려면 **TouchDesigner 설치, 프로젝터 연결, 카메라–프로젝터 좌표 보정**이 필요합니다. 프로젝터가 없어도 저장 영상과 화면 미리보기로 송수신·그래픽을 확인할 수 있습니다. 현재 제공물은 TouchDesigner에서 노드 네트워크를 만드는 Python 스크립트입니다. 이 PC에는 TouchDesigner가 설치되어 있지 않아 앱 안에서의 실행과 실제 투사 정합은 아직 확인하지 않았습니다. 설치 후 스크립트로 네트워크를 만들고 `.toe` 프로젝트로 저장합니다.

## 설치와 준비

1. [Derivative 공식 다운로드](https://derivative.ca/download)에서 Windows용 TouchDesigner를 설치하고 실행합니다. 계정·라이선스 설정은 앱에서 진행합니다.
2. 개인 학습·비상업 작업이면 무료 Non-Commercial 라이선스를 사용할 수 있습니다. 해당 라이선스는 영상 해상도가 1280×1280으로 제한되어 이 프로토타입은 기본 1280×720을 사용합니다. [공식 Non-Commercial 안내](https://derivative.ca/UserGuide/TouchDesigner_Non-Commercial)
3. Gemini 2는 기존 USB 3 연결을 사용합니다. Orbbec Viewer와 다른 카메라 프로그램은 종료합니다.
4. 실제 투사를 할 때는 프로젝터를 PC에 연결하고 Windows에서 **디스플레이 확장**을 선택합니다. 카메라·프로젝터의 위치와 각도를 고정하고 초점을 맞춥니다.

첫 정합 실험은 **책의 평평한 표지, 판, 상자의 한 면**으로 진행하세요. 이번 보정은 네 점을 이용한 평면 변환입니다. 상판에서 만든 보정을 높이가 다른 텀블러 몸통에 그대로 적용할 수 없고, 곡면 전체에 대한 3D 프로젝션 맵핑도 아직 아닙니다.

## TouchDesigner 네트워크 만들기

새 기본 프로젝트를 열고 **Dialogs → Textport**를 엽니다. 아래 한 줄을 붙여 넣습니다. 폴더를 옮겼다면 경로를 바꾸세요.

```python
import runpy; runpy.run_path(r"C:\work\things-with-souls\projection_system\gemini_surface_probe\touchdesigner\bootstrap.py", init_globals={"op": op})
```

`/project1/gemini_projection` 안에 다음 노드가 만들어집니다.

| 노드 | 역할 |
| --- | --- |
| `udp_in` | 같은 PC의 UDP 7000 포트에서 JSON 수신 |
| `runtime` | 패킷 상태, 보정 파일, 그래픽 렌더링 연결 |
| `effect` → `out1` | 사물 영역 안에 그린 움직이는 그래픽 |
| `frame_tick` | 매 프레임 갱신. 새 메시지가 없어도 통신 끊김을 확인 |
| `status` | 수신·보정·렌더링 상태 또는 오류 표시 |
| `window1` | 출력 창과 프로젝터 디스플레이 설정 |
| `read_me` | 네트워크 안에서 보는 간단한 안내 |

동일한 이름의 네트워크가 있으면 실행을 멈추고 기존 내용을 보존합니다. 처음 실행할 때는 출력 창을 열거나 기존 Perform Window를 바꾸지 않습니다. 네트워크 생성 후 **Ctrl+S로 `.toe`를 저장**하세요.

콜백 코드는 DAT 안에 들어가며, 공유 렌더러인 `projection_render.py`는 `Sourcefolder`에서 읽습니다. 프로젝트를 다른 PC로 옮길 때는 `gemini_surface_probe` 폴더도 함께 옮기고 `Sourcefolder`를 수정합니다. `.toe`를 다시 열면 이전에 수신했던 사물을 되살리지 않고 새 패킷을 기다립니다.

## 프로젝터 없이 먼저 확인

프로젝트 루트의 PowerShell에서 저장된 실제 텀블러 영상을 엽니다.

```powershell
.\gemini_surface_probe\run_demo.cmd --td
```

실제 카메라로 확인하려면 다음 명령을 사용합니다.

```powershell
.\gemini_surface_probe\run_camera.cmd --td
```

1. Python 화면에서 사용할 사물을 클릭합니다. 이때 해당 분석 프레임이 고정됩니다.
2. 텀블러가 다른 종류로 오인되었으면 `T`로 몸통 기준을 적용하고 외곽선을 확인합니다.
3. **P**를 눌러 선택 사물을 투사 대상으로 지정합니다. 다시 P를 누르면 전송할 대상을 해제합니다. 처음부터 임의의 사물을 투사하지 않습니다.
4. TouchDesigner의 `out1`을 확인합니다. `Preview`가 켜진 기본 상태에서는 카메라의 정규화 위치에 맞춰 그래픽이 나타납니다. 이것은 화면 미리보기이며 실제 프로젝터 정합을 뜻하지 않습니다.

Python의 `--td-port`와 TouchDesigner의 `Port`를 같은 값으로 맞추면 포트를 바꿀 수 있습니다. 기본 전송 주기는 초당 최대 5회이며, 고정 프레임도 계속 보냅니다. 첫 버전은 **같은 PC의 127.0.0.1 연결**을 사용합니다. 별도 PC 간 연결은 포함하지 않습니다.

## 출력 파라미터

`gemini_projection` 컴포넌트를 선택하면 `Gemini Projection` 페이지가 있습니다.

| 파라미터 | 기본값·용도 |
| --- | --- |
| `Port` | 7000, Python `--td-port`와 일치 |
| `Width` / `Height` | 1280 / 720, 출력 영상 해상도 |
| `Preview` | On, 보정 없는 화면 미리보기 |
| `Calibration` | Off, On이면 네 개 보정 마커를 출력 |
| `Outputenabled` | On, Off이면 검은 영상 |
| `Timeout` | 2초, 새 패킷이 없을 때 사물 그래픽 제거 |
| `Sourcefolder` | `projection_render.py`가 들어 있는 폴더 |
| `Calibrationfile` | 카메라–프로젝터 평면 보정 JSON 파일 |

프로젝터를 연결하기 전 `window1`의 **Open as Separate Window**로 일반 출력 창을 확인할 수 있습니다. 실제 프로젝터 출력은 `window1`에서 **Justify and Offset To → Specify Display**, 프로젝터의 **Display** 번호, **Opening Size → Fill Location**, **Borders → Off**를 설정하고 **Open as Perform Window**를 사용합니다. 모니터 번호는 PC마다 다르므로 Windows 디스플레이 식별 기능으로 확인하세요. 보정과 실제 효과 출력에 같은 창 배치·해상도·확대 설정을 유지합니다. [Window COMP 공식 안내](https://derivative.ca/UserGuide/Window_COMP)

## 실제 사물에 맞추는 네 점 보정

보정 중에는 Python 인식 프로그램을 닫아 카메라를 놓아줍니다. TouchDesigner는 그대로 실행합니다.

1. 카메라와 프로젝터를 고정합니다. 보정 마커 네 개가 모두 **같은 평면**에 비치고 카메라에도 보이게 배치합니다. 흰 판·책 표지처럼 무늬가 적은 평면이 편합니다. 마커가 출력 폭·높이의 70%에 걸쳐 있으므로 작은 책 표지에 들어오지 않으면 프로젝터가 비추는 범위를 조정하거나, 대상 면과 같은 평면에 놓은 더 큰 기준판을 사용합니다.
2. TouchDesigner에서 `Calibration`을 On으로 켜고 프로젝터 출력 창을 엽니다. 네 점의 순서는 **1 빨강(좌상), 2 초록(우상), 3 파랑(우하), 4 노랑(좌하)**입니다. 이 방향은 프로젝터 출력 영상 기준이며 카메라 영상에서는 다르게 보일 수 있습니다.
3. PowerShell에서 보정 프로그램을 실행합니다.

```powershell
.\.venv-gemini\Scripts\python.exe .\gemini_surface_probe\projection_calibrate.py --projector-width 1280 --projector-height 720
```

4. 보정 창에서 `Space`로 마커가 보이는 RGB 프레임을 고정합니다. 카메라 영상 속 마커 중심을 **빨강 → 초록 → 파랑 → 노랑** 순서로 클릭합니다. `Backspace`는 마지막 점 취소, `R`은 전체 점 초기화입니다.
5. 네 점을 확인한 뒤 `S`로 저장하고 보정 프로그램을 종료합니다. 기본 저장 파일은 `gemini_surface_probe/projector_calibration.json`입니다. 기존 보정을 바꾸려면 명령에 `--overwrite`를 추가합니다.
6. TouchDesigner의 `Calibrationfile`에 저장한 파일을 지정합니다. `Calibration`을 Off, **`Preview`도 Off**로 바꿉니다.
7. 인식 프로그램을 다시 `--td`로 실행하고 사물을 선택한 뒤 P를 누릅니다. **보정한 평면 위의 사물 영역**에 그래픽이 맞는지 확인합니다.

기존 카메라 RGB 해상도와 보정 당시 해상도, 출력 영상 해상도가 맞아야 합니다. 네 점으로 변환을 만든 뒤에는 **보정에 쓰지 않은 위치**에서도 그래픽의 위치를 확인하세요. 네 점 자체가 맞는 것만으로 전체 면의 정합 정확도가 검증되지는 않습니다.

카메라·프로젝터 위치, 렌즈 줌, 디스플레이 배치, 키스톤 또는 출력 크기를 바꾸면 다시 보정합니다. 상판 보정으로 높은 사물의 앞면을 맞추려면 별도 평면 보정 또는 향후 3D 카메라–프로젝터 교정이 필요합니다.

## 데이터와 실패 상태

- 전송 내용은 선택 사물의 ID·이름·외곽선·구멍·경계 상자·중심·L/C/R 후보 정보입니다. 전체 RGB 영상은 UDP로 보내지 않습니다.
- 카메라 위치는 좌상단 원점의 정규화 좌표입니다. TouchDesigner 어댑터가 TOP 배열의 위아래 방향을 변환합니다. 마커 순서가 뒤집혀 보이면 보정을 진행하기 전에 출력 방향부터 확인하세요.
- 대상을 해제하거나 검출에서 사라지면 그래픽을 지웁니다. 같은 사물이 사라졌다고 다른 사물로 자동 전환하지 않습니다.
- 메시지가 끊기면 기본 2초 후 검은 영상으로 바뀝니다. TouchDesigner가 프레임 처리를 멈추거나 앱 자체가 멈추면 화면 갱신도 멈추므로 이 기능은 정지한 앱의 마지막 화면까지 지울 수는 없습니다.
- 고정 프레임은 계속 유효한 대상으로 전송됩니다. 고정 후 사물이 움직여도 인식하지 않으므로 카메라·사물 위치를 유지하세요. 위치가 바뀌면 투사를 해제하고 새 프레임에서 다시 선택합니다.
- `Preview`가 Off인데 보정 파일이 없거나 손상됐거나 해상도가 다르면 검은 영상과 오류 상태를 표시합니다. `status` DAT를 확인하세요.
- 투사광 때문에 RGB 외곽선이 달라질 수 있습니다. 첫 실험은 효과가 꺼진 상태에서 사물을 인식·고정한 뒤 그래픽을 켜서 진행합니다.

현재는 외곽선에 제한된 간단한 애니메이션과 수동 평면 보정입니다. 실시간 곡면 복원·자동 보정·다중 프로젝터·음성과 그래픽의 동기화는 별도 단계입니다.

## 확인한 범위

2026-12-05 전체 Python 테스트 **191개**, TouchDesigner 어댑터 모의 실행 테스트 **5개**가 통과했습니다. 저장된 실제 Gemini 2 텀블러 영상과 인식 모델을 사용해 로컬 UDP 송신→수신→그래픽 생성, P로 대상 지정·해제까지 확인했습니다. 이 입력의 몸통 외곽선은 53개 꼭짓점, 전송 패킷은 2,342바이트였습니다. 결과 이미지는 `auto_validation/touchdesigner_transport/`에 있으며, 화면 미리보기일 뿐 실제 투사 정합 결과는 아닙니다.

```powershell
.\.venv-gemini\Scripts\python.exe -m unittest discover -s .\gemini_surface_probe\tests -q
.\.venv-gemini\Scripts\python.exe .\gemini_surface_probe\touchdesigner\test_adapter.py -q
```

구현에 사용한 공식 API: [UDP In DAT](https://derivative.ca/UserGuide/UDP_In_DAT), [UDP 콜백](https://derivative.ca/UserGuide/UdpinDAT_Class), [Script TOP](https://derivative.ca/UserGuide/Script_TOP), [Execute DAT](https://derivative.ca/UserGuide/Execute_DAT), [커스텀 파라미터](https://derivative.ca/UserGuide/Page_Class).

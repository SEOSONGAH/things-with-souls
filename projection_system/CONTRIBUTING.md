# 투사 시스템 협업 안내

## 작업 범위

이 시스템의 코드·의존성·문서는 `projection_system/` 안에서 관리합니다. 다른 팀 시스템의 폴더나 실행 환경은 담당자와 협의한 뒤 변경하세요. 시스템 간 연결이 필요하면 입력·출력 형식과 실행 책임을 먼저 문서화합니다.

`codex/` 또는 팀에서 합의한 별도 작업 브랜치에서 변경하고, 변경 이유와 검사 결과를 포함해 검토 요청을 만드세요. Python 의존성을 바꾸면 요구사항·Windows 설치 제약·설치 안내를 함께 갱신합니다.

## 주요 코드 위치

| 위치 | 책임 |
| --- | --- |
| `scenario_console.py`, `scenario_workflow_ui.py` | 통합 GUI와 단계별 안내 |
| `scenario_project.py`, `scenario_playback.py` | 프로젝트 형식, 콘텐츠 가져오기, 장면 진행·음성 |
| `scenario_runtime.py`, `scenario_setup.py` | 카메라·프로젝터 프로세스, 역할과 보정 설정 |
| `app.py`, `auto_segment.py`, `camera.py` | 카메라 입력과 사물 인식 |
| `projection_render.py`, `projection_surface.py`, `projection_plane.py` | 외곽선 제한과 사물별 투사 변환 |
| `planar_surface_editor.py`, `projection_surface_editor.py` | 직접 조절하는 앞면·영상 보정 |
| `live_camera_feed.py` | 인식 결과 고정 중 실시간 카메라 관찰 |
| `tests/` | 자동 검사 |

파일은 모두 `gemini_surface_probe/` 기준입니다. `touchdesigner/` 코드는 이전 실험의 호환성 자료이며 현재 기본 실행 흐름에는 필요하지 않습니다.

## 커밋하기 전

1. 관련 자동 검사를 실행합니다. 렌더링·카메라 프로세스·저장 형식 변경은 전체 검사도 실행합니다.
2. 실제 화면이 바뀌면 Windows GUI에서 작은 창, 적용·취소, 종료 흐름을 확인합니다.
3. `git diff --stat`과 `git status`에서 로컬 영상·카메라 캡처·개인 경로·장비 보정·실험 로그가 섞이지 않았는지 확인합니다.
4. 보정 상태를 저장했다는 사실을 다른 PC에서 실물 정렬이 검증됐다는 뜻으로 처리하지 않습니다.

## 공용 콘텐츠 수정

공유할 영상·음성은 `scenario_projects/starter/assets/`에 넣고 `starter/project.json`에서 상대 경로로 연결합니다. `projection_setup.display_index`는 `null`, `role_profiles`는 빈 객체로 유지합니다. 장면의 영상·음성 연결과 길이는 함께 확인하세요.

실행 중 저장되는 `default/project.json`은 작업용 사본입니다. 공용 시나리오 변경을 반영할 때에는 배치값을 제거하고 필요한 장면·미디어 변경만 `starter`에 옮기세요. 기존 작업용 사본은 자동 갱신되지 않습니다.

모델 파일과 Python 가상환경은 커밋하지 않습니다. 패키지와 모델의 출처는 설치 스크립트에 명시하며 원래 제공자의 이용 조건을 따릅니다.

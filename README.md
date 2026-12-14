# Things with Souls

사물 인터랙션 프로젝트의 공동 작업 저장소입니다. 시스템별 코드는 각 전용 폴더에서 관리합니다.

| 폴더 | 내용 | 실행 환경 |
| --- | --- | --- |
| [projection_system](projection_system/) | 카메라 사물 인식, 빔 투사, 보정, 시나리오 영상·음성 재생 | Windows x64 / Python 3.12 |
| [robot_system](robot_system/) | 로봇 시뮬레이터, 파이 연결, 투사 작업실로 영상 전송 | Python 3.12 / 브라우저 |

Windows에서 두 시스템을 함께 사용할 때는 [영상과 음성 준비 및 실행 안내](robot_system/README_연결.md)를 확인한 뒤 [start_pc.cmd](start_pc.cmd)를 실행하세요. 장비 없이 연습할 때는 `start_pc.cmd --no-pi`를 사용합니다.

투사 시스템의 설치·실행은 [projection_system/README.md](projection_system/README.md)를 참고하세요.
다른 시스템은 별도 최상위 폴더에 추가하고, 연결 방식은 각 담당자와 합의해 문서화합니다.

현재 등록된 영상과 음성은 이 프로젝트의 제공 자료입니다. 외부 재사용 권한은 별도로 확인하세요.

# Things with Souls

사물 인터랙션 프로젝트의 공동 작업 저장소입니다. 시스템별 코드는 각 전용 폴더에서 관리합니다.

| 폴더 | 내용 | 실행 환경 |
| --- | --- | --- |
| [projection_system](projection_system/) | 카메라 사물 인식, 빔 투사, 보정, 시나리오 영상·음성 재생 | Windows x64 / Python 3.12 |
| [robot](robot/) | 로봇 행동 시뮬레이터 웹앱, 라즈베리파이(tumbler) 서보 연동, 태블릿 조종기, 카메라 보기·캘리브레이션 | Python 3 (표준 라이브러리만), 브라우저 |

투사 시스템의 설치·실행은 [projection_system/README.md](projection_system/README.md), 로봇 시스템은 [robot/README.md](robot/README.md)를 참고하세요.
다른 시스템은 별도 최상위 폴더에 추가하고, 연결 방식은 각 담당자와 합의해 문서화합니다.

현재 등록된 영상과 음성은 이 프로젝트의 제공 자료입니다. 외부 재사용 권한은 별도로 확인하세요.

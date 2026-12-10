"""Local camera/projector test controls; no TouchDesigner installation is needed."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent
DEFAULT_CALIBRATION = ROOT / 'projector_calibration.json'
DEFAULT_PREFERENCES = ROOT / 'projection_preferences.json'
RECOGNITION_MODELS = {
    'broad': ROOT / 'models' / 'yoloe-26n-seg-pf.pt',
    'standard': ROOT / 'models' / 'yolo11n-seg.pt',
}
RECOGNITION_LABELS = {
    'broad': '다양한 사물 외곽선 (권장)',
    'standard': '기본 사물 (빠름)',
}


def parse_args(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', nargs='?', default='gui',
                        choices=('gui', 'legacy-gui', 'check', 'camera', 'recognize', 'calibrate', 'project', 'surface', 'scenarios'))
    parser.add_argument('--project', type=Path, help='Scenario project JSON for the integrated workbench')
    parser.add_argument('--display', type=int, help='1-based external display number')
    parser.add_argument('--calibration', type=Path, default=DEFAULT_CALIBRATION)
    parser.add_argument('--overwrite', action='store_true', help='Back up and replace an existing calibration')
    parser.add_argument('--marker-box', type=float, nargs=4, default=[.15, .15, .85, .85],
                        metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'))
    parser.add_argument('--device-index', type=int, default=0)
    parser.add_argument('--width', type=int, default=1280, help='Requested camera width before calibration')
    parser.add_argument('--fps', type=int, default=30)
    parser.add_argument('--imgsz', type=int, default=960, help='Object recognition input size, a multiple of 32')
    parser.add_argument('--recognition-model', choices=tuple(RECOGNITION_MODELS), default='broad',
                        help='Object contour recognition model (default: broad)')
    parser.add_argument('--confidence', type=float, default=.20, help='Detection threshold from 0.05 to 1.0')
    parser.add_argument('--effect', choices=('points', 'bands', 'media', 'grid', 'ripple'))
    parser.add_argument('--media', type=Path, help='Local image or silent looping video')
    parser.add_argument('--media-library', type=Path, help='Per-session A-H media slot JSON')
    parser.add_argument('--point-radius', type=int, default=8)
    parser.add_argument('--margin-px', type=int, default=3)
    selection_mode = parser.add_mutually_exclusive_group()
    selection_mode.add_argument('--multi-object', dest='multi_object', action='store_true',
                                help='Select several objects and project the same content simultaneously (default)')
    selection_mode.add_argument('--single-object', dest='multi_object', action='store_false',
                                help='Select only one object')
    parser.set_defaults(multi_object=True)
    parser.add_argument('--local-affine', action='store_true', help='Approximate only a small front patch during calibration')
    parser.add_argument('--stop-file', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--camera-worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(arguments)
    args.effect = args.effect or ('grid' if args.mode == 'surface' else 'points')
    if args.mode == 'surface':
        if args.effect not in ('grid', 'ripple'):
            parser.error('surface mode uses --effect grid or ripple.')
        if not any(value in ('--multi-object', '--single-object') for value in arguments):
            args.multi_object = False
    elif args.effect in ('grid', 'ripple'):
        parser.error('Use surface mode for grid/ripple tests.')
    args.content_explicit = any(value.split('=', 1)[0] in ('--effect', '--media', '--media-library') for value in arguments)
    if args.device_index < 0 or not 160 <= args.width <= 1920 or not 1 <= args.fps <= 30:
        parser.error('Invalid camera settings.')
    if args.display is not None and args.display < 1:
        parser.error('--display must be a positive display number.')
    if not 32 <= args.imgsz <= 1920 or args.imgsz % 32:
        parser.error('--imgsz must be a multiple of 32 between 32 and 1920.')
    if not .05 <= args.confidence <= 1:
        parser.error('--confidence must be between 0.05 and 1.0.')
    if not 1 <= args.point_radius <= 64 or not 0 <= args.margin_px <= 100:
        parser.error('--point-radius must be 1-64; --margin-px must be 0-100.')
    if args.effect == 'media' and args.media is None and args.media_library is None:
        parser.error('Use --effect media with --media FILE or --media-library JSON.')
    if args.effect != 'media' and (args.media is not None or args.media_library is not None):
        parser.error('Media files and libraries require --effect media.')
    args.calibration = args.calibration.resolve()
    if args.stop_file is not None:
        args.stop_file = args.stop_file.resolve()
    if args.media is not None:
        args.media = args.media.resolve()
    if args.media_library is not None:
        args.media_library = args.media_library.resolve()
    if args.project is not None:
        args.project = args.project.resolve()
    # Only a value the caller actually supplied may override persisted project
    # settings. Parser defaults belong to standalone workers, not this handoff.
    provided = {value.split('=', 1)[0] for value in arguments if value.startswith('--')}
    args.unified_argv = []
    for option in ('--project', '--display', '--calibration', '--device-index', '--width',
                   '--fps', '--imgsz', '--confidence', '--recognition-model', '--margin-px'):
        if option in provided:
            args.unified_argv.extend((option, str(getattr(args, option[2:].replace('-', '_')))))
    return args


def stopped(path):
    return path is not None and path.exists()


def signature(path):
    return path.read_bytes() if path.is_file() else None


def build_recognition_command(args, stop_file, *, camera_width=None, publish=False):
    prepare_content_library(args)
    command = ['app.py', '--device-index', str(args.device_index), '--fps', str(args.fps),
               '--stop-file', str(stop_file), '--rgb-only', '--projection-mode',
               '--project-region', 'object', '--width', str(camera_width or args.width),
               '--model', str(RECOGNITION_MODELS[args.recognition_model]),
               '--confidence', str(args.confidence),
               '--imgsz', str(args.imgsz), '--point-radius', str(args.point_radius),
               '--margin-px', str(args.margin_px)]
    if args.multi_object:
        command.append('--multi-object')
    if args.mode == 'surface':
        command.append('--surface-test')
    if args.media_library is not None:
        command += ['--media-library', str(args.media_library)]
    if publish:
        command.append('--project')
        if args.effect == 'media' and args.media is not None:
            command += ['--project-content-name', args.media.name]
    return command


def prepare_content_library(args):
    if args.media_library is None:
        return {}
    from projection_preferences import read_media_library
    slots = read_media_library(args.media_library)
    if args.media is not None and args.media.resolve() != slots['A']:
        raise ValueError('기본 미디어와 영상 슬롯 A가 다릅니다.')
    args.media = slots['A']
    return slots


def initial_content_settings(args, preferences_path=None, project_dir=None):
    from projection_preferences import ContentSelection, PreferenceLoad, load_preferences, validate_selection

    if args.mode == 'surface':
        return PreferenceLoad(None, '수동 왜곡·확산 테스트는 저장된 영상 설정을 사용하거나 변경하지 않습니다.')
    if args.mode in ('gui', 'legacy-gui') and not args.content_explicit:
        return load_preferences(preferences_path or DEFAULT_PREFERENCES, project_dir or ROOT)
    try:
        slots = prepare_content_library(args) if args.media_library is not None else None
    except (OSError, ValueError) as exc:
        return PreferenceLoad(None, f'지정한 영상 슬롯 목록을 사용할 수 없습니다: {exc}', True)
    selection = ContentSelection(args.effect, args.media, slots)
    try:
        validate_selection(selection)
        return PreferenceLoad(selection, '실행 명령에서 지정한 투사 내용을 사용합니다.')
    except (OSError, ValueError) as exc:
        return PreferenceLoad(selection, f'지정한 투사 내용을 사용할 수 없습니다: {exc}', True)


def content_title(selection):
    if selection is None:
        return '내용 선택 필요'
    if selection.effect == 'points':
        return '임시 점'
    if selection.effect == 'bands':
        return '움직이는 띠'
    if selection.media is None:
        return '이미지 · 영상 파일 선택 필요'
    kind = '이미지' if selection.media.suffix.lower() in ('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff') else '영상'
    count = len(selection.media_slots) if selection.media_slots is not None else 1
    suffix = f' · 등록 영상 {count}개' if count > 1 else ''
    return f'{kind} · A: {selection.media.name}{suffix}'


def projection_stage_guide(selection, multi_object=False):
    guide = dict(STAGE_GUIDES['project'])
    content = '점'
    if selection is not None and selection.effect != 'points':
        content = '영상' if selection.effect == 'media' else '움직이는 띠'
        if selection.effect == 'media' and selection.media is not None and content_title(selection).startswith('이미지'):
            content = '이미지'
        guide.update(
            title=f'3단계 · 실제 사물에 {content} 투사',
            result=f'투사할 내용: {content_title(selection)}. 시작 직후의 검정 화면은 정상이며 직접 빔 출력을 켜야 합니다.',
            actions=f'① 인식 창에서 사용할 사물을 클릭해 고정하세요.\n② 「실제 빔 출력 시작 (P)」을 누르세요.\n③ 실제 사물 위에 선택한 {content}이 나오는지 보세요.\n④ 벗어나면 P로 끄고 2단계 보정을 다시 하세요.',
            complete=f'완료 기준: 실제 사물 위의 {content}이 원하는 영역 안에 맞습니다. 카메라 화면의 점은 영역 확인용이며 선택한 콘텐츠를 대신하지 않습니다.',
        )
    if multi_object:
        media_slots = selection is not None and selection.effect == 'media'
        guide.update(
            title=f'3단계 · 여러 사물에 {content} 동시 투사',
            actions=('① 사물을 클릭해 장면을 고정하고 다른 사물도 클릭해 추가하세요.\n'
                     '② 사물별 영상 버튼으로 등록된 A~H 중 영상을 고르세요.\n'
                     '③ 선택을 마치고 P로 함께 시작하세요. 다시 클릭하면 제외됩니다.\n'
                     '④ 움직였으면 Space로 모두 끄고 다시 인식·선택하세요.' if media_slots else
                     '① 첫 사물을 클릭해 장면을 고정하고 다른 사물도 클릭하세요.\n'
                     '② 다시 클릭하면 제외됩니다. 선택을 마친 뒤 P를 누르세요.\n'
                     f'③ 선택한 모든 사물 위에 {content}이 나오는지 보세요.\n'
                     '④ 움직였으면 Space로 모두 끄고 다시 인식·선택하세요.'),
            next='같은 슬롯을 고르면 같은 영상·재생 시점이 적용됩니다. 새 장면에서는 다시 선택·배정하세요.\n'
                 '보정은 한 평면을 공유합니다. 다른 높이·각도의 면은 정합을 보장하지 않습니다.',
        )
    return guide


def recognition_stage_guide(multi_object=False, selection=None):
    guide = dict(STAGE_GUIDES['recognize'])
    if multi_object:
        guide.update(
            title='1단계 · 여러 사물의 외곽선 확인',
            actions='① 첫 사물을 클릭하면 현재 장면이 고정됩니다.\n'
                    '② 원하는 사물을 더 클릭해 추가하고, 다시 클릭해 제외하세요.\n'
                    '③ 각 사물의 외곽선과 내부 점이 맞는지 확인하세요.\n'
                    '④ 움직였으면 Space로 선택을 지우고 다시 인식하세요.',
            complete='완료 기준: 직접 고른 사물들의 외곽선과 내부 점이 맞습니다. 배경을 포함한 전체 자동 선택은 하지 않습니다.',
        )
        if selection is not None and selection.effect == 'media':
            guide['next'] = '사물별 영상 버튼으로 등록 슬롯을 미리 배정할 수 있습니다.\n3단계는 새 장면이므로 사물 선택과 영상 배정을 다시 하세요.'
    return guide


def build_commands(args, display, ready_file, stop_file):
    """Validate the complete run before opening a projector or camera."""
    from projection_render import load_calibration, marker_points_from_box
    if args.mode in ('recognize', 'project'):
        prepare_content_library(args)

    common = ['--fullscreen', '--clean', '--display', str(display.index),
              '--width', str(display.width), '--height', str(display.height),
              '--ready-file', str(ready_file), '--stop-file', str(stop_file)]
    camera_common = ['--device-index', str(args.device_index), '--fps', str(args.fps),
                     '--stop-file', str(stop_file)]
    if args.mode == 'recognize':
        return (['projection_preview.py', *common, '--blank'],
                build_recognition_command(args, stop_file))
    if args.mode == 'calibrate':
        marker_points_from_box(args.marker_box)
        if args.calibration.exists() and not args.overwrite:
            raise FileExistsError('보정 파일이 이미 있습니다. 새 보정을 만들려면 덮어쓰기를 선택하세요.')
        marker = ['--marker-box', *(str(v) for v in args.marker_box)]
        output = ['projection_preview.py', *common, '--pattern', *marker]
        camera = ['projection_calibrate.py', *camera_common, '--width', str(args.width),
                  '--projector-width', str(display.width), '--projector-height', str(display.height),
                  '--output', str(args.calibration), '--exit-on-save', *marker]
        if args.overwrite:
            camera.append('--overwrite')
        if args.local_affine:
            camera.append('--local-affine')
        return output, camera
    if args.mode in ('project', 'surface'):
        if not args.calibration.is_file():
            raise FileNotFoundError('저장된 보정이 없습니다. 먼저 네 점 보정을 완료하세요.')
        calibration = load_calibration(args.calibration,
                                       projector_size=[display.width, display.height])
        if args.effect == 'media':
            from projection_content import ProjectionContent
            with ProjectionContent(args.media):
                pass  # Decode before launching either child or opening the projector.
        output = ['projection_preview.py', *common, '--projector',
                  '--calibration', str(args.calibration), '--effect', args.effect,
                  '--point-radius', str(args.point_radius), '--margin-px', str(args.margin_px)]
        if args.mode == 'surface':
            output.append('--surface-controls')
        if args.media is not None:
            output += ['--media', str(args.media)]
        if args.media_library is not None:
            output += ['--media-library', str(args.media_library)]
        camera = build_recognition_command(args, stop_file,
                                           camera_width=calibration['camera_size'][0], publish=True)
        return output, camera
    raise ValueError('A paired session must be recognize, calibrate, project or surface.')


class OwnedProcesses:
    """Only stop children launched by this run; release camera/output together."""
    def __init__(self, stop_file):
        self.stop_file = stop_file
        self.children = []

    def start(self, command):
        child = subprocess.Popen([sys.executable, '-u', str(ROOT / command[0]), *command[1:]],
                                 cwd=str(ROOT), stdout=sys.stdout, stderr=sys.stderr,
                                 creationflags=(subprocess.CREATE_NO_WINDOW
                                       if sys.platform == 'win32' else 0))
        self.children.append(child)
        return child

    @staticmethod
    def stop_tree(child):
        """Stop an unresponsive owned launch, including Windows venv descendants."""
        if child.poll() is not None:
            return
        if sys.platform == 'win32':
            taskkill = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'taskkill.exe'
            result = subprocess.run([str(taskkill), '/PID', str(child.pid), '/T', '/F'],
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=5, creationflags=subprocess.CREATE_NO_WINDOW,
                                    text=True, errors='replace', check=False)
            if result.returncode and child.poll() is None:
                raise RuntimeError(f'이 실행의 프로세스 트리를 종료하지 못했습니다 (PID {child.pid}): {result.stdout.strip()}')
            child.wait(timeout=2)
            return
        child.terminate()
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=2)

    def close(self):
        self.stop_file.touch(exist_ok=True)
        deadline = time.monotonic() + 5
        errors = []
        for child in self.children:
            remaining = max(.05, deadline - time.monotonic())
            try:
                child.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    self.stop_tree(child)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    errors.append(str(exc))
        if errors:
            raise RuntimeError('테스트 종료 오류: ' + '; '.join(errors))


def wait_ready(child, path, stop_file, display, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stopped(stop_file):
            return False
        if child.poll() is not None:
            raise RuntimeError('프로젝터 출력 창을 열지 못했습니다. 출력 오류 기록을 확인하세요.')
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                time.sleep(.05)
                continue
            if [data.get('width'), data.get('height')] != [display.width, display.height]:
                raise RuntimeError('프로젝터 출력 크기가 선택한 화면과 다릅니다.')
            if (data.get('display') or {}).get('index') != display.index:
                raise RuntimeError('프로젝터 출력 화면이 선택한 화면과 다릅니다.')
            return True
        time.sleep(.05)
    raise RuntimeError('프로젝터 출력 준비 시간이 초과되었습니다.')


def run_pair(args):
    from projection_display import choose_display, enable_dpi_awareness

    enable_dpi_awareness()
    display = choose_display(args.display)
    base = ROOT / 'auto_validation' / 'standalone_logs'
    base.mkdir(parents=True, exist_ok=True)
    session_dir = Path(tempfile.mkdtemp(prefix=datetime.now().strftime('%Y%m%d_%H%M%S_'), dir=base))
    stop_file = args.stop_file or session_dir / 'stop'
    ready_file = session_dir / 'output_ready.json'
    output_command, camera_command = build_commands(args, display, ready_file, stop_file)
    before = signature(args.calibration) if args.mode == 'calibrate' else None
    if args.mode == 'calibrate' and before is not None:
        shutil.copy2(args.calibration, session_dir / 'calibration_before.json')
        print(f'기존 보정 백업: {session_dir / "calibration_before.json"}', flush=True)
    children = OwnedProcesses(stop_file)
    try:
        if stopped(stop_file):
            return 0
        output = children.start(output_command)
        if not wait_ready(output, ready_file, stop_file, display):
            return 0
        camera = children.start(camera_command)
        print({'calibrate': '보정: Space → 빨강·초록·파랑·노랑 중심 클릭 → S 저장.',
               'recognize': '프로젝터를 검정으로 유지합니다. 카메라 창에서 사물을 선택해 외곽선·점을 확인하세요.',
               'project': '사물을 클릭하여 고정한 뒤 P로 투사 시작/중지. Q 또는 Esc로 종료.',
               'surface': '노트·시계 한 개를 클릭한 뒤 P. 사물 왜곡·확산 조절 창에서 격자 → 네 모서리 → 확산 순서로 확인하세요.'}[args.mode], flush=True)
        while not stopped(stop_file):
            camera_code, output_code = camera.poll(), output.poll()
            if camera_code is not None:
                if camera_code:
                    raise RuntimeError(f'카메라 프로그램이 오류로 종료되었습니다 (코드 {camera_code}).')
                if args.mode == 'calibrate':
                    after = signature(args.calibration)
                    if after is None or after == before:
                        print('보정이 저장되지 않은 상태로 종료했습니다.', flush=True)
                        return 2
                    print(f'보정 저장 완료: {args.calibration}', flush=True)
                return 0
            if output_code is not None:
                if output_code:
                    raise RuntimeError(f'프로젝터 출력이 오류로 종료되었습니다 (코드 {output_code}).')
                print('출력 창을 닫아 카메라도 함께 종료합니다.', flush=True)
                return 0
            time.sleep(.1)
        print('테스트를 중지했습니다.', flush=True)
        return 0
    finally:
        children.close()


def camera_view(args):
    import cv2
    from projection_display import enable_dpi_awareness
    from rgb_camera import RGBSource

    enable_dpi_awareness()
    title = 'Gemini 2 | Camera placement - Q or ESC to close'
    created = False
    try:
        with RGBSource(device_index=args.device_index, width=args.width, fps=args.fps) as camera:
            last = time.monotonic()
            while not stopped(args.stop_file):
                frame = camera.read(timeout_ms=100)
                if frame is None:
                    if time.monotonic() - last > 12:
                        raise RuntimeError('12초 동안 카메라 영상을 받지 못했습니다. USB 연결을 확인하세요.')
                    continue
                last = time.monotonic()
                if not created:
                    cv2.namedWindow(title, cv2.WINDOW_AUTOSIZE)
                    cv2.moveWindow(title, 40, 60)
                    created = True
                cv2.imshow(title, frame.color_bgr)
                if cv2.waitKey(20) & 255 in (27, ord('q'), ord('Q')):
                    break
                if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                    break
        return 0
    finally:
        if created:
            try:
                cv2.destroyWindow(title)
            except cv2.error:
                pass  # Closing the camera window already removes it on some backends.


def run_camera_session(args):
    """Keep Stop responsive even if a native camera startup call hangs."""
    base = ROOT / 'auto_validation' / 'standalone_logs'
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix='camera_', dir=base))
    stop_file = args.stop_file or folder / 'stop'
    children = OwnedProcesses(stop_file)
    try:
        if stopped(stop_file):
            return 0
        command = (build_recognition_command(args, stop_file) if args.mode == 'recognize' else
                   ['projector_test.py', 'camera', '--camera-worker',
                    '--stop-file', str(stop_file), '--device-index', str(args.device_index),
                    '--width', str(args.width), '--fps', str(args.fps)])
        worker = children.start(command)
        while not stopped(stop_file):
            code = worker.poll()
            if code is not None:
                return code
            time.sleep(.1)
        return 0
    finally:
        children.close()


def run_recognition_session(args):
    from projection_display import list_displays

    if args.display is not None:
        return run_pair(args)  # An explicitly selected missing display must not silently fall back.
    secondary = [display for display in list_displays() if not display.primary]
    if not secondary:
        print('외부 화면이 없어 카메라 인식 창만 엽니다.', flush=True)
        return run_camera_session(args)
    if len(secondary) > 1:
        raise ValueError('외부 화면이 여러 개입니다. 프로젝터 화면을 선택하거나 --display로 지정하세요.')
    args.display = secondary[0].index
    return run_pair(args)


def check_environment(args):
    import cv2
    from projection_display import enable_dpi_awareness, list_displays
    from rgb_camera import list_devices

    enable_dpi_awareness()
    report = {'python': sys.version, 'opencv': cv2.__version__,
              'displays': [asdict(item) for item in list_displays()],
              'cameras': [{k: v for k, v in device.items() if k != 'serial'}
                          for device in list_devices()],
              'calibration_exists': args.calibration.is_file()}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


STAGE_GUIDES = {
    'camera': {
        'title': '배치 확인 · 카메라 원본',
        'result': '카메라가 보는 원본 영상입니다. 외곽선 인식이나 실제 점 투사는 하지 않습니다.',
        'actions': '① 카메라 화면에 텀블러 전체가 들어오게 놓으세요.\n② 카메라와 빔을 고정하고 사물에 초점을 맞추세요.',
        'complete': '사물이 선명하게 보이면 배치 확인을 마친 것입니다.',
        'next': '다음: 「1단계로」를 눌러 외곽선과 내부 점을 확인하세요.',
    },
    'recognize': {
        'title': '1단계 · 사물 외곽선 확인',
        'result': '지금 보이는 점은 카메라 화면의 확인용 표시입니다. 연결된 빔은 검정으로 유지합니다.',
        'actions': '① 열리는 인식 창에서 사용할 사물을 클릭하세요.\n② 사물 전체의 외곽선과 그 안의 점을 확인하세요.\n③ 외곽선이 맞으면 아래 「2단계로」를 누르세요.',
        'complete': '완료 기준: 선택한 사물의 외곽선이 맞고 점이 안쪽에 보입니다. 실제 사물에 빔이 맞은 상태는 아닙니다.',
        'next': '다음: 카메라와 빔의 위치를 맞추는 보정을 진행합니다.',
    },
    'calibrate': {
        'title': '2단계 · 카메라와 빔 위치 맞추기',
        'result': '실제 빔에 네 색 마커가 나옵니다. 카메라 화면에서 그 마커를 짚어 두 위치를 연결합니다.',
        'actions': '① 네 마커가 같은 평평한 면에 모두 비치게 하세요.\n② 보정 창에서 Space로 영상을 멈추세요.\n③ 빨강 → 초록 → 파랑 → 노랑 중심을 클릭하세요.\n④ S로 저장하세요. 저장하면 보정 창이 닫힙니다.',
        'complete': '완료 기준: 실제 마커 네 곳을 클릭하고 S로 새 보정을 저장했습니다. 실제 사물의 정합 확인은 3단계입니다.',
        'next': '다음: 저장이 끝나면 「3단계로」를 눌러 실제 사물 위 점을 확인하세요.',
    },
    'project': {
        'title': '3단계 · 실제 사물에 점 투사',
        'result': '이번에는 실제 사물에 빔을 켭니다. 시작 직후의 검정 화면은 정상이며 직접 투사를 켜야 합니다.',
        'actions': '① 인식 창에서 사용할 사물을 클릭해 고정하세요.\n② 「실제 빔 출력 시작 (P)」을 누르세요.\n③ 카메라 화면이 아니라 실제 사물 위의 점을 보세요.\n④ 점이 벗어나면 P로 끄고 2단계 보정을 다시 하세요.',
        'complete': '완료 기준: 실제 사물 위에 점이 비치고 원하는 영역 안에 맞습니다. 프로그램은 이 정확도를 자동 판정하지 않습니다.',
        'next': '카메라·빔·사물의 면이 바뀌었으면 다시 보정하세요. 끝났으면 「테스트 중지」를 누르세요.',
    },
    'surface': {
        'title': '수동 왜곡·확산 테스트 · 평평한 면 한 개',
        'result': '선택한 사물 안쪽에 격자·원을 출력합니다. 실제 빔을 보며 영상 모양을 조절하세요.',
        'actions': '① 인식 창에서 노트나 시계 한 개를 클릭하고 P를 누르세요.\n'
                   '② 「사물 왜곡·확산 조절」 창에서 격자·원을 확인하세요.\n'
                   '③ 네 모서리를 조절해 실제 면에서 원·격자를 맞추세요.\n'
                   '④ 확산 모드로 바꾸고 중심·속도·밝기를 조절하세요.',
        'complete': '완료 기준: 실제 면에서 원이 자연스럽고 확산이 외곽선 안쪽에 머뭅니다. 정확도는 직접 확인해야 합니다.',
        'next': '이 조절은 영상 모양만 바꿉니다. 외곽선 위치가 틀리면 2단계 보정부터 다시 하세요.\n'
                '평평한 노트·시계용 테스트입니다. 텀블러 전체 곡면 보정은 아닙니다.',
    },
}


def following_stage(mode):
    return {'camera': 'recognize', 'recognize': 'calibrate', 'calibrate': 'project',
            'project': 'calibrate', 'surface': 'calibrate'}.get(mode, 'recognize')


class StageTransition:
    """A user-requested transition waits for the owned supervisor to exit."""
    def __init__(self):
        self.mode = None
        self.active = False
        self.pending = None

    def started(self, mode):
        self.mode, self.active, self.pending = mode, True, None

    def request(self, target, *, launch, stop):
        if target not in STAGE_GUIDES:
            raise ValueError('Unknown stage.')
        if self.active:
            self.pending = target
            stop()
        else:
            launch(target)

    def finished(self, exit_code, *, calibration_saved=False):
        self.active = False
        target, self.pending = self.pending, None
        if exit_code != 0:
            return None
        if self.mode == 'calibrate' and target == 'project' and not calibration_saved:
            return None
        return target

    def cancel(self):
        self.pending = None


HELP_TEXT = '''노트·시계의 영상이 측면 투사로 찌그러지나요?
실제 대상 면으로 2단계 위치 보정을 마친 뒤 「수동 왜곡·확산 테스트」를 여세요.
인식 창에서 평평한 노트나 시계 한 개를 클릭하고 P를 누릅니다.
「사물 왜곡·확산 조절」 창의 네 모서리를 움직이며 실제 사물의 원·격자를 확인하세요.
확산 모드에서는 중심·속도·밝기를 바꿀 수 있습니다. 출력은 최종적으로 외곽선 안쪽으로 잘립니다.
영상 모양 보정은 외곽선 위치 보정을 대신하지 않습니다. 물체 전체의 곡면·초점·가림 보정도 아닙니다.
이 테스트는 저장된 eyes 영상 설정을 바꾸지 않습니다. 기본적으로 한 사물씩 시험합니다.

지금 점은 보이는데 다음에 무엇을 하나요?
1단계 점은 카메라 화면 확인용입니다. 사물 외곽선이 맞으면 「2단계로」를 누르세요.
현재 인식 창을 프로그램이 닫은 다음 보정 창을 엽니다. 직접 여러 창을 정리할 필요가 없습니다.

여러 사물을 동시에 비추려면?
설정의 「여러 사물 선택 · 사물별 영상 동시 투사」를 켭니다. 기본값은 켜짐이며 다음 실행에 적용됩니다.
첫 사물을 클릭해 현재 장면을 고정하고, 원하는 사물을 하나씩 더 클릭하세요. 다시 클릭하면 그 사물은 제외됩니다.
선택을 마친 다음 3단계에서 P를 누르면 선택한 사물들에 함께 출력합니다. 자동으로 모든 검출을 선택하지 않습니다.
설정에서 실제 영상 파일을 슬롯 A~H에 등록하세요. A는 현재 기본 영상이며 나머지는 직접 파일을 골라야 합니다.
인식 창의 사물별 영상 버튼을 누르면 등록된 슬롯만 순환합니다. 같은 슬롯은 같은 영상·재생 시점으로 출력됩니다.
각 사물에 다른 슬롯을 지정하면 서로 다른 영상을 함께 투사합니다. 슬롯 등록은 장면별 보정을 새로 만드는 기능은 아닙니다.
선택과 배정은 고정한 장면에만 적용됩니다. 3단계로 새 창을 열거나 Space로 다시 인식하면 새로 선택·배정하세요.
Space는 모든 출력을 끄고 선택을 초기화한 다음 다시 인식합니다. 고정 장면에서 사물이 움직이면 다시 선택하세요.
현재 보정은 하나의 평면을 가정합니다. 서로 다른 높이·각도에 있는 사물 면은 동시에 정확히 맞지 않을 수 있습니다.

2단계는 무엇을 맞추나요?
카메라 픽셀과 프로젝터 픽셀의 관계를 맞춥니다. 실제 면에 비친 네 마커를 카메라 영상에서 클릭하세요.
Space로 영상 고정 → 빨강·초록·파랑·노랑 중심 클릭 → S 저장 순서입니다.
임의의 사물 모서리나 화면 모서리를 찍으면 실제 빔과의 대응이 만들어지지 않습니다.

빔이 검정인데 고장인가요?
1단계에서는 바탕화면의 빛이 인식을 방해하지 않도록 검정으로 유지합니다.
3단계도 처음에는 검정입니다. 인식 창에서 사물을 선택하고 「실제 빔 출력 시작 (P)」을 눌러야 실제 빔이 켜집니다.
대상이 없거나 전송이 끊기면 검정으로 돌아갑니다.

외곽선이나 점이 안 보입니다
카메라에 사물 전체가 충분히 크게 보이는지, 빛과 배경이 외곽선을 가리지 않는지 확인하세요.
검출된 사물을 클릭해 선택합니다. 점 반경과 안쪽 여백이 너무 크면 좁은 영역에 점이 들어가지 않습니다.
「설정」에서 반경·여백을 줄여 다시 시작할 수 있습니다. 인식되지 않은 사물에 임의로 점을 만들지는 않습니다.

카메라에는 맞는데 실제 점이 옆으로 벗어납니다
P로 투사를 끈 뒤 2단계로 돌아가세요. 보정한 면과 지금 사물 면의 높이·각도가 다르면 맞지 않습니다.
카메라·프로젝터 위치, 렌즈 줌, 키스톤, 출력 크기 또는 대상 면을 바꿨으면 다시 보정해야 합니다.
보정에 쓰지 않은 위치에서도 실제 점이 맞는지 확인하세요.

텀블러처럼 좁고 굽은 면은 어떻게 하나요?
사물 전체 외곽선을 찾았어도 곡면 전체의 정확한 투사 보정이 끝난 것은 아닙니다.
우선 앞쪽의 좁은 면에 네 마커가 들어오게 설정 탭의 마커 위치(%)를 줄이세요.
필요하면 「작은 앞면 부분만 근사 보정」을 사용합니다. 이 보정은 네 점 안쪽만 출력하며 전체 곡면을 펼치거나 보정하지 않습니다.
처음에는 평평한 판이나 책 표지에서 동작을 익히는 편이 수월합니다.

보정 파일이 이미 있는데 다시 해야 하나요?
파일 존재는 저장 기록일 뿐 현재 배치에 맞는다는 보증이 아닙니다.
새 배치에는 다시 보정하고, 같은 배치라도 3단계에서 실제 사물 위 점을 확인하세요.
새 보정을 저장하지 않고 창을 닫으면 이전 파일이 남아 있을 수 있습니다.

단계를 옮기거나 종료하려면?
「다음 단계」는 현재 카메라와 출력을 닫은 것이 확인된 뒤 다음 창을 엽니다.
보정은 S로 저장한 뒤 이동하세요. 「테스트 중지」는 진행 중인 실행과 예약된 이동을 함께 취소합니다.
3단계 창을 열어도 투사는 자동으로 켜지지 않습니다. 사물 선택 후 「실제 빔 출력 시작 (P)」을 직접 누릅니다.
카메라 화면의 점과 실제 빔 점은 각각 배치되므로 개수와 위치가 같지 않을 수 있습니다. 실제 사물 밖으로 빛이 나가는지를 확인하세요.

시작이 오래 걸리거나 오류가 나면?
인식 모델을 처음 읽을 때 창이 늦게 열릴 수 있습니다. 같은 버튼을 반복해서 누르지 마세요.
계속 열리지 않으면 테스트를 중지하고 「실행 기록」 탭의 오류를 확인하세요.
카메라는 한 프로그램만 사용할 수 있으므로 다른 카메라 앱을 닫습니다.
'''


def gui(args):
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError as exc:
        raise RuntimeError('GUI를 열 수 없습니다. projector_test.py recognize / calibrate / project 명령을 사용하세요.') from exc
    from projection_display import enable_dpi_awareness, list_displays
    from projection_preferences import (ContentSelection, save_preferences, validate_selection,
                                        write_media_library)

    enable_dpi_awareness()
    initial_content = initial_content_settings(args)
    root = tk.Tk()
    root.title('사물 투사 테스트')
    root.geometry('920x880+40+20')
    root.minsize(860, 780)
    body = ttk.Frame(root, padding=22)
    body.pack(fill='both', expand=True)
    ttk.Label(body, text='카메라 · 빔 프로젝터 사물 투사', font=('맑은 고딕', 17, 'bold')).pack(anchor='w')
    ttk.Label(body, text='1. 사물 외곽선·점 확인   →   2. 네 점 보정   →   3. 사물에 투사',
              font=('맑은 고딕', 11)).pack(anchor='w', pady=(10, 16))
    tabs = ttk.Notebook(body)
    tabs.pack(fill='both', expand=True)
    run_tab = ttk.Frame(tabs, padding=12)
    settings_shell = ttk.Frame(tabs)
    tabs.add(run_tab, text='테스트 실행')
    scenario_tab = ttk.Frame(tabs, padding=16)
    tabs.add(scenario_tab, text='ZIP · 시나리오')
    tabs.add(settings_shell, text='설정')
    help_tab = ttk.Frame(tabs, padding=12)
    log_tab = ttk.Frame(tabs, padding=12)
    tabs.add(help_tab, text='단계별 도움말')
    tabs.add(log_tab, text='실행 기록')
    settings_canvas = tk.Canvas(settings_shell, highlightthickness=0)
    settings_scroll = ttk.Scrollbar(settings_shell, orient='vertical', command=settings_canvas.yview)
    settings_canvas.configure(yscrollcommand=settings_scroll.set)
    settings_scroll.pack(side='right', fill='y')
    settings_canvas.pack(side='left', fill='both', expand=True)
    settings_tab = ttk.Frame(settings_canvas, padding=18)
    settings_window = settings_canvas.create_window((0, 0), window=settings_tab, anchor='nw')
    settings_tab.bind('<Configure>', lambda _event: settings_canvas.configure(scrollregion=settings_canvas.bbox('all')))
    settings_canvas.bind('<Configure>', lambda event: settings_canvas.itemconfigure(settings_window, width=event.width))
    help_scroll = ttk.Scrollbar(help_tab, orient='vertical')
    help_scroll.pack(side='right', fill='y')
    help_text = tk.Text(help_tab, wrap='word', font=('맑은 고딕', 11), padx=12, pady=10,
                        yscrollcommand=help_scroll.set)
    help_text.pack(fill='both', expand=True)
    help_scroll.configure(command=help_text.yview)
    help_text.insert('1.0', HELP_TEXT)
    help_text.configure(state='disabled')
    body = run_tab
    controls = []
    flow = StageTransition()
    stage_title = tk.StringVar()
    result_label = tk.StringVar()
    actions_label = tk.StringVar()
    complete_label = tk.StringVar()
    next_label = tk.StringVar()
    selection_summary = tk.StringVar()
    content_summary = tk.StringVar()
    content_notice = tk.StringVar(value=initial_content.message)
    content_main_notice = tk.StringVar()
    content_state = {'updating': False, 'error': initial_content.error}
    ttk.Label(body, textvariable=stage_title, font=('맑은 고딕', 14, 'bold')).pack(anchor='w', pady=(0, 8))
    ttk.Label(body, textvariable=result_label, wraplength=820, foreground='#174b75',
              font=('맑은 고딕', 11)).pack(anchor='w', pady=(0, 10))
    guide_card = ttk.LabelFrame(body, text='지금 할 일', padding=12)
    guide_card.pack(fill='x')
    ttk.Label(guide_card, textvariable=actions_label, wraplength=790,
              font=('맑은 고딕', 11)).pack(anchor='w')
    ttk.Label(body, textvariable=complete_label, wraplength=820).pack(anchor='w', pady=(9, 5))
    ttk.Label(body, textvariable=next_label, wraplength=820,
              foreground='#174b75').pack(anchor='w', pady=(0, 12))
    ttk.Label(body, textvariable=selection_summary, wraplength=820).pack(anchor='w', pady=(0, 7))

    def show_stage(mode, state):
        if mode == 'project':
            guide = projection_stage_guide(selected_content(), multi_object=multi_object.get())
        elif mode == 'recognize':
            guide = recognition_stage_guide(multi_object.get(), selected_content())
        else:
            guide = STAGE_GUIDES[mode]
        stage_title.set(f'{guide["title"]} · {state}')
        result_label.set(guide['result'])
        actions_label.set(guide['actions'])
        complete_label.set(guide['complete'])
        next_label.set(guide['next'])
        selection_summary.set('선택 방식: 평평한 사물 한 개 · 사물 클릭 후 P · 영상 모양과 확산을 별도 창에서 조절'
                              if mode == 'surface' else
                              ('선택 방식: 여러 사물 · 클릭으로 추가 / 다시 클릭해 제외 · 선택을 마친 뒤 P로 함께 시작'
                               if multi_object.get() else '선택 방식: 한 사물 · 사용할 사물을 클릭한 뒤 P로 시작'))

    def field_row(label, variable, values=None, lower=None, upper=None, increment=1, width=16):
        row = ttk.Frame(settings_tab)
        row.pack(fill='x', pady=6)
        ttk.Label(row, text=label, width=25).pack(side='left')
        if values:
            widget = ttk.Combobox(row, textvariable=variable, values=values, state='readonly', width=width)
            controls.append((widget, 'readonly'))
        else:
            widget = ttk.Spinbox(row, textvariable=variable, from_=lower, to=upper,
                                 increment=increment, width=width)
            controls.append((widget, 'normal'))
        widget.pack(side='left')
        return widget

    camera_width = tk.StringVar(value=str(args.width))
    camera_fps = tk.StringVar(value=str(args.fps))
    recognition_size = tk.StringVar(value=str(args.imgsz))
    recognition_model = tk.StringVar(value=RECOGNITION_LABELS[args.recognition_model])
    confidence = tk.StringVar(value=f'{args.confidence:.2f}')
    device_index = tk.StringVar(value=str(args.device_index))
    point_radius = tk.StringVar(value=str(args.point_radius))
    margin_px = tk.StringVar(value=str(args.margin_px))
    marker_values = [tk.StringVar(value=f'{v * 100:g}') for v in args.marker_box]
    local_affine = tk.BooleanVar(value=args.local_affine)
    multi_object = tk.BooleanVar(value=args.multi_object)
    ttk.Label(settings_tab, text='카메라와 임시 점', font=('맑은 고딕', 12, 'bold')).pack(anchor='w', pady=(0, 6))
    multi_box = ttk.Checkbutton(settings_tab, text='여러 사물 선택 · 사물별 영상 동시 투사', variable=multi_object)
    multi_box.pack(anchor='w', pady=(2, 5))
    controls.append((multi_box, 'normal'))
    ttk.Label(settings_tab, text='직접 클릭한 사물만 선택합니다. 다시 클릭하면 제외하며, 다음 실행부터 적용됩니다.\n'
              '영상 슬롯 A~H를 사물마다 배정할 수 있습니다. 보정은 하나의 평면을 공유합니다.',
              wraplength=680).pack(anchor='w', pady=(0, 8))

    def update_selection_summary(*_unused):
        selection_summary.set('선택 방식: 여러 사물 · 클릭으로 추가 / 다시 클릭해 제외 · 선택을 마친 뒤 P로 함께 시작'
                              if multi_object.get() else '선택 방식: 한 사물 · 사용할 사물을 클릭한 뒤 P로 시작')
        if flow.mode is not None:
            show_stage(flow.mode, '실행 중' if flow.active else '창 닫힘')

    multi_object.trace_add('write', update_selection_summary)
    update_selection_summary()
    field_row('카메라 영상 폭', camera_width, values=('640', '1280', '1920'))
    field_row('카메라 프레임 설정', camera_fps, values=('15', '30'))
    field_row('인식 방식', recognition_model, values=tuple(RECOGNITION_LABELS.values()), width=32)
    field_row('검출 기준', confidence, lower=.05, upper=1, increment=.05)
    ttk.Label(settings_tab, text='다양한 사물 외곽선은 노트·텀블러처럼 기본 방식이 놓치는 사물에도 사용합니다.\n'
              '사물 이름이 틀릴 수 있으니 실제 외곽선을 확인하세요. 기준을 낮추면 오인식도 늘 수 있습니다.\n'
              '인식 방식·검출 기준 변경은 다음 실행부터 적용됩니다. 실행을 중지한 뒤 다시 시작하세요.',
              wraplength=680).pack(anchor='w', pady=(4, 10))
    field_row('인식 입력 크기', recognition_size, values=('640', '960', '1280'))
    field_row('카메라 번호 (0부터)', device_index, lower=0, upper=8)
    field_row('임시 점 반경 (픽셀)', point_radius, lower=1, upper=64)
    field_row('외곽선 안쪽 여백 (픽셀)', margin_px, lower=0, upper=100)
    ttk.Label(settings_tab, text='인식 화면의 점·여백은 카메라 픽셀, 실제 출력은 프로젝터 픽셀 기준입니다.\n'
              '인식 입력 크기를 높이면 작은 사물에 유리할 수 있지만 처리 속도는 낮아집니다.',
              wraplength=680).pack(anchor='w', pady=(4, 18))
    ttk.Label(settings_tab, text='보정 마커 위치', font=('맑은 고딕', 12, 'bold')).pack(anchor='w')
    marker_row = ttk.Frame(settings_tab)
    marker_row.pack(fill='x', pady=10)
    for name, variable in zip(('왼쪽 %', '위 %', '오른쪽 %', '아래 %'), marker_values):
        ttk.Label(marker_row, text=name).pack(side='left', padx=(0, 3))
        widget = ttk.Spinbox(marker_row, textvariable=variable, from_=0, to=100, increment=1, width=6)
        widget.pack(side='left', padx=(0, 12))
        controls.append((widget, 'normal'))
    local_box = ttk.Checkbutton(settings_tab, text='작은 앞면 부분만 근사 보정', variable=local_affine)
    local_box.pack(anchor='w', pady=5)
    controls.append((local_box, 'normal'))
    ttk.Label(settings_tab, text='네 마커는 실제 투사할 면에 모두 들어와야 합니다.\n'
              '작은 앞면 근사는 네 점 안쪽에만 출력하며 사물 전체나 곡면 전체를 보정하지 않습니다.\n'
              '설정은 다음 실행에 적용됩니다. 카메라·프로젝터 위치 또는 대상 면이 바뀌면 다시 보정하세요.',
              wraplength=680).pack(anchor='w', pady=10)
    display_row = ttk.Frame(body)
    display_row.pack(fill='x', pady=(0, 6))
    ttk.Label(display_row, text='프로젝터 화면').pack(side='left', padx=(0, 12))
    display_combo = ttk.Combobox(display_row, state='readonly', width=44)
    display_combo.pack(side='left', fill='x', expand=True)
    available = []
    status = tk.StringVar(value='준비 중')
    calibration_label = tk.StringVar()
    current = {'process': None, 'stop_file': None, 'log_file': None, 'log_handle': None, 'mode': None,
               'calibration_before': None, 'calibration_saved': False}
    closing = {'value': False}

    def refresh():
        nonlocal available
        try:
            available = [d for d in list_displays() if not d.primary]
            display_combo['values'] = [f'{d.index}번 화면 — {d.name} — {d.width}×{d.height}' for d in available]
            selected = next((i for i, d in enumerate(available) if d.index == args.display), 0)
            if available:
                display_combo.current(selected)
                status.set('아래 「1단계 시작」을 누르세요. 외곽선·점을 확인한 다음 이 제어창으로 돌아오면 됩니다.')
            else:
                display_combo.set('외부 화면이 없습니다')
                status.set('빔 프로젝터를 연결하고 Windows 디스플레이를 확장한 뒤 새로고침하세요.')
        except (OSError, RuntimeError, ValueError) as exc:
            status.set(str(exc))
        calibration_label.set('보정 파일 있음 · 현재 배치의 실제 정합은 3단계에서 확인해야 합니다.'
                              if args.calibration.is_file() else '보정 파일 없음 · 2단계에서 실제 마커를 클릭해 저장하세요.')

    refresh_button = ttk.Button(display_row, text='새로고침', command=refresh)
    refresh_button.pack(side='left', padx=(8, 0))
    ttk.Label(body, textvariable=calibration_label, wraplength=820).pack(anchor='w', pady=(2, 12))
    content_status_row = ttk.Frame(body)
    content_status_row.pack(fill='x', pady=(0, 6))
    ttk.Label(content_status_row, textvariable=content_summary, wraplength=680,
              font=('맑은 고딕', 10, 'bold')).pack(side='left', fill='x', expand=True)
    ttk.Button(content_status_row, text='투사 내용 바꾸기', command=lambda: tabs.select(settings_shell)).pack(side='right')
    ttk.Label(body, textvariable=content_main_notice, wraplength=820).pack(anchor='w', pady=(0, 10))
    content_box = ttk.LabelFrame(settings_tab, text='3단계에서 투사할 내용', padding=10)
    content_box.pack(fill='x', pady=(0, 12))
    effect_names = {'임시 점': 'points', '움직이는 띠': 'bands', '내 이미지 · 영상': 'media'}
    selected_initial = initial_content.selection
    effect_label = tk.StringVar(value=(next(name for name, key in effect_names.items() if key == selected_initial.effect)
                                       if selected_initial is not None else '내용 선택 필요'))
    media_path = tk.StringVar(value=str(selected_initial.media) if selected_initial and selected_initial.media else '')
    slot_paths = (dict(selected_initial.media_slots) if selected_initial and selected_initial.media_slots is not None
                  else {'A': selected_initial.media} if selected_initial and selected_initial.media else {})
    slot_labels = {slot: tk.StringVar() for slot in 'ABCDEFGH'}
    content_row = ttk.Frame(content_box)
    content_row.pack(fill='x')
    effect_combo = ttk.Combobox(content_row, textvariable=effect_label, values=list(effect_names),
                                state='readonly', width=22)
    effect_combo.pack(side='left')
    controls.append((effect_combo, 'readonly'))

    def selected_content():
        effect = effect_names.get(effect_label.get())
        if effect is None:
            return None
        path = Path(media_path.get()).resolve() if media_path.get() else None
        return ContentSelection(effect, path, dict(slot_paths))

    def update_slot_labels():
        for slot, label in slot_labels.items():
            path = slot_paths.get(slot)
            label.set(path.name if isinstance(path, Path) else '미등록')

    def update_content_summary():
        selection = selected_content()
        suffix = ' · 설정 확인 필요' if content_state['error'] else ''
        content_summary.set('현재 투사 내용: ' + content_title(selection) + suffix)
        content_main_notice.set('내용 설정을 사용할 수 없습니다. 「투사 내용 바꾸기」에서 오류 안내를 확인하고 다시 선택하세요.'
                                if content_state['error'] else content_notice.get())
        if flow.mode == 'project':
            show_stage('project', '실행 중' if flow.active else '창 닫힘')

    def persist_content(*_unused):
        if content_state['updating']:
            return
        selection = selected_content()
        try:
            if selection is None:
                raise ValueError('투사할 내용을 선택하세요.')
            save_preferences(DEFAULT_PREFERENCES, selection, ROOT)
            content_state['error'] = False
            content_notice.set('선택한 내용을 저장했습니다. 다음에 이 제어창을 열어도 유지됩니다.')
        except (OSError, ValueError) as exc:
            content_state['error'] = True
            content_notice.set(f'투사 내용 선택을 저장하지 못했습니다: {exc}')
        update_content_summary()

    def choose_media():
        choose_slot('A')

    def choose_slot(slot):
        if slot != 'A' and 'A' not in slot_paths:
            messagebox.showinfo('기본 영상 등록', '먼저 슬롯 A에 기본 영상을 등록하세요.', parent=root)
            return
        selected = filedialog.askopenfilename(parent=root, title=f'슬롯 {slot}에 사용할 로컬 이미지 또는 영상',
                 filetypes=[('이미지 · 영상', '*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.mp4 *.avi *.mov *.mkv *.webm'),
                            ('모든 파일', '*.*')])
        if selected:
            content_state['updating'] = True
            try:
                slot_paths[slot] = Path(selected).resolve()
                if slot == 'A':
                    media_path.set(selected)
                effect_label.set('내 이미지 · 영상')
            finally:
                content_state['updating'] = False
            update_slot_labels()
            persist_content()

    def clear_slot(slot):
        if slot == 'A':
            return
        slot_paths.pop(slot, None)
        update_slot_labels()
        persist_content()

    media_button = ttk.Button(content_row, text='기본 영상 A 선택…', command=choose_media)
    media_button.pack(side='left', padx=10)
    controls.append((media_button, 'normal'))
    ttk.Label(content_box, textvariable=media_path, wraplength=680).pack(anchor='w', pady=(6, 0))
    ttk.Label(content_box, text='기본값은 외곽선 안쪽의 임시 점입니다. 이미지·영상은 파일 선택 후 사용하며 영상 소리는 재생하지 않습니다.',
              wraplength=680).pack(anchor='w', pady=(5, 0))
    ttk.Label(content_box, textvariable=content_notice, wraplength=680).pack(anchor='w', pady=(5, 0))
    library_box = ttk.LabelFrame(settings_tab, text='사물별 영상 슬롯 · A~H (최대 8개)', padding=10)
    library_box.pack(fill='x', pady=(0, 12))
    ttk.Label(library_box, text='실제 파일을 등록한 슬롯만 인식 창에서 선택할 수 있습니다.\n'
              '실행 중에는 편집할 수 없으며, 다음 실행에 새 목록을 적용합니다.', wraplength=680).pack(anchor='w', pady=(0, 8))
    for slot in 'ABCDEFGH':
        row = ttk.Frame(library_box)
        row.pack(fill='x', pady=3)
        ttk.Label(row, text=slot, width=3, font=('맑은 고딕', 10, 'bold')).pack(side='left')
        ttk.Label(row, textvariable=slot_labels[slot], width=39, wraplength=390).pack(side='left', fill='x', expand=True)
        register = ttk.Button(row, text='등록 / 교체', command=lambda value=slot: choose_slot(value))
        register.pack(side='left', padx=5)
        controls.append((register, 'normal'))
        if slot != 'A':
            clear = ttk.Button(row, text='해제', command=lambda value=slot: clear_slot(value))
            clear.pack(side='left')
            controls.append((clear, 'normal'))
        else:
            ttk.Label(row, text='기본 영상', width=8).pack(side='left')
    update_slot_labels()
    # Install the trace only after restoring the initial values. Reading saved
    # content must never rewrite the preference or trigger a selection loop.
    effect_label.trace_add('write', persist_content)
    update_content_summary()
    buttons = []

    def update_next_button():
        label = {'camera': '배치 확인 완료 → 1단계로', 'recognize': '외곽선 확인 완료 → 2단계로',
                 'calibrate': '보정 저장 완료 → 3단계로', 'project': '위치가 어긋나면 → 2단계 다시',
                 'surface': '외곽선 위치가 어긋나면 → 2단계 다시'}.get(flow.mode, '1단계 시작 · 사물 외곽선 확인')
        next_button.configure(text=label, state='normal')

    def stop(cancel_transition=True):
        if cancel_transition:
            flow.cancel()
        if current['stop_file']:
            current['stop_file'].touch(exist_ok=True)
            status.set('현재 카메라와 출력 창이 완전히 닫힐 때까지 기다리고 있습니다…')

    def request_next():
        target = following_stage(flow.mode)
        if flow.mode == 'calibrate' and target == 'project':
            newly_saved = (signature(args.calibration) is not None and
                           signature(args.calibration) != current['calibration_before'])
            if not newly_saved and not current['calibration_saved']:
                messagebox.showinfo('먼저 보정을 저장하세요',
                    '보정 창에서 Space → 빨강·초록·파랑·노랑 중심 클릭 → S 저장을 마치세요.\n'
                    '지금 보정 창은 닫지 않습니다. 기존 파일이 있어도 이번 배치의 새 보정 저장을 대신하지 않습니다.', parent=root)
                return
        if flow.active:
            next_button.configure(text='현재 창을 닫고 다음 단계로 이동 중…', state='disabled')
            flow.request(target, launch=launch, stop=lambda: stop(cancel_transition=False))
        else:
            flow.request(target, launch=launch, stop=lambda: None)

    def finish_poll():
        process = current['process']
        if process is None:
            return
        code = process.poll()
        if code is None:
            root.after(200, finish_poll)
            return
        current['log_handle'].close()
        text = current['log_file'].read_text(encoding='utf-8', errors='replace')
        log.configure(state='normal')
        log.delete('1.0', 'end')
        log.insert('end', text[-4500:])
        log.see('end')
        log.configure(state='disabled')
        current['process'] = None
        saved = (current['mode'] == 'calibrate' and signature(args.calibration) is not None
                 and signature(args.calibration) != current['calibration_before'])
        current['calibration_saved'] = saved
        next_mode = flow.finished(code, calibration_saved=saved)
        for button in buttons:
            button.configure(state='normal')
        for control, state in controls:
            control.configure(state=state)
        refresh_button.configure(state='normal')
        display_combo.configure(state='readonly')
        stop_button.configure(state='disabled')
        calibration_label.set('보정 파일 있음 · 현재 배치의 실제 정합은 3단계에서 확인해야 합니다.'
                              if args.calibration.is_file() else '보정 파일 없음 · 2단계에서 저장하세요.')
        show_stage(current['mode'], '창 닫힘')
        if code not in (0, 2):
            status.set('실행 오류로 종료했습니다. 「실행 기록」 탭을 확인하세요. 다음 단계는 자동으로 시작하지 않습니다.')
        elif current['mode'] == 'calibrate':
            status.set('새 보정을 저장했습니다. 「3단계로」를 눌러 실제 사물 위 점의 위치를 확인하세요.' if saved else
                       '새 보정을 저장하지 않았습니다. 2단계를 다시 시작해 S로 저장하세요. 기존 파일만으로 현재 배치를 확인할 수는 없습니다.')
        else:
            status.set({'recognize': '외곽선과 내부 점 확인을 마쳤다면 「2단계로」를 누르세요. 아직 실제 사물에 점을 투사한 것은 아닙니다.',
                        'camera': '사물 배치가 준비되었다면 「1단계로」를 누르세요.',
                        'project': '실제 빔 출력을 종료했습니다. 위치가 어긋났다면 2단계 보정을 다시 진행하세요.',
                        'surface': '왜곡·확산 테스트를 종료했습니다. 같은 배치에서는 다시 실행하고 사물을 선택해 시험할 수 있습니다.'}[current['mode']])
        update_next_button()
        if closing['value']:
            root.destroy()
        elif next_mode is not None:
            root.after_idle(lambda: launch(next_mode))

    def launch(mode):
        if current['process'] is not None:
            return
        index = display_combo.current()
        if mode in ('calibrate', 'project', 'surface') and (index < 0 or index >= len(available)):
            messagebox.showerror('프로젝터 연결', '확장 디스플레이로 연결한 프로젝터가 필요합니다.', parent=root)
            return
        overwrite = False
        if mode == 'calibrate' and args.calibration.exists():
            overwrite = messagebox.askyesno('새 보정', '기존 보정을 백업하고 새 보정으로 바꿀까요?', parent=root)
            if not overwrite:
                return
        if mode in ('project', 'surface') and not args.calibration.is_file():
            messagebox.showinfo('보정 필요', '먼저 2단계에서 실제 마커 네 곳을 클릭하고 S로 보정을 저장하세요.', parent=root)
            return
        try:
            width, fps, size = int(camera_width.get()), int(camera_fps.get()), int(recognition_size.get())
            threshold = float(confidence.get())
            model = next((key for key, label in RECOGNITION_LABELS.items()
                          if label == recognition_model.get()), None)
            if model is None or not .05 <= threshold <= 1:
                raise ValueError('인식 방식을 선택하고 검출 기준을 0.05~1.00 사이로 입력하세요.')
            device, radius, margin = int(device_index.get()), int(point_radius.get()), int(margin_px.get())
            markers = [float(v.get()) / 100 for v in marker_values]
            from projection_render import marker_points_from_box
            marker_points_from_box(markers)
            if (not 160 <= width <= 1920 or not 1 <= fps <= 30 or not 32 <= size <= 1920
                    or size % 32 or device < 0 or not 1 <= radius <= 64 or not 0 <= margin <= 100):
                raise ValueError('카메라와 점 설정 범위를 확인하세요.')
        except (ValueError, TypeError) as exc:
            messagebox.showerror('설정 확인', str(exc), parent=root)
            return
        selection = selected_content()
        effect = 'grid' if mode == 'surface' else (selection.effect if selection is not None else 'points')
        if mode == 'project' or (mode == 'recognize' and effect == 'media'):
            try:
                if selection is None:
                    raise ValueError('설정 탭에서 투사할 내용을 먼저 선택하세요.')
                validate_selection(selection)
            except (OSError, ValueError) as exc:
                content_state['error'] = True
                content_notice.set(str(exc))
                update_content_summary()
                messagebox.showerror('투사 내용 확인', str(exc), parent=root)
                return
        base = ROOT / 'auto_validation' / 'standalone_logs'
        base.mkdir(parents=True, exist_ok=True)
        folder = Path(tempfile.mkdtemp(prefix='control_', dir=base))
        stop_file, log_file = folder / 'stop', folder / 'run.log'
        library_path = None
        if mode in ('recognize', 'project') and effect == 'media':
            try:
                library_path = write_media_library(folder / 'media_library.json', selection)
            except (OSError, ValueError) as exc:
                messagebox.showerror('영상 슬롯 확인', str(exc), parent=root)
                return
        command = [sys.executable, '-u', str(Path(__file__).resolve()), mode,
                   '--calibration', str(args.calibration), '--stop-file', str(stop_file),
                   '--device-index', str(device), '--width', str(width), '--fps', str(fps),
                   '--recognition-model', model, '--confidence', str(threshold),
                   '--imgsz', str(size), '--point-radius', str(radius), '--margin-px', str(margin)]
        command.append('--multi-object' if multi_object.get() and mode != 'surface' else '--single-object')
        if mode in ('calibrate', 'project', 'surface'):
            command += ['--display', str(available[index].index), '--marker-box',
                        *(str(v) for v in markers)]
        elif mode == 'recognize' and 0 <= index < len(available):
            command += ['--display', str(available[index].index)]
        if mode == 'calibrate' and local_affine.get():
            command.append('--local-affine')
        if mode in ('project', 'surface') or library_path is not None:
            command += ['--effect', effect]
            if effect == 'media':
                command += ['--media', media_path.get()]
        if library_path is not None:
            command += ['--media-library', str(library_path)]
        if overwrite:
            command.append('--overwrite')
        calibration_before = signature(args.calibration)
        handle = log_file.open('w', encoding='utf-8')
        try:
            process = subprocess.Popen(command, cwd=str(ROOT), stdout=handle, stderr=subprocess.STDOUT,
                                       env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                       creationflags=(subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0))
        except OSError as exc:
            handle.close()
            messagebox.showerror('실행 오류', str(exc), parent=root)
            return
        current.update(process=process, stop_file=stop_file, log_file=log_file, log_handle=handle, mode=mode,
                       calibration_before=calibration_before, calibration_saved=False)
        flow.started(mode)
        show_stage(mode, '실행 중')
        for button in buttons:
            button.configure(state='disabled')
        for control, _state in controls:
            control.configure(state='disabled')
        refresh_button.configure(state='disabled')
        display_combo.configure(state='disabled')
        stop_button.configure(state='normal')
        update_next_button()
        status.set('별도 카메라 창에서 위의 「지금 할 일」을 따라 하세요. 인식 모델을 읽을 때는 창이 늦게 열릴 수 있습니다.\n'
                   '이 제어창의 다음 단계 버튼이 현재 창 정리도 처리합니다.')
        root.after(200, finish_poll)

    stage_buttons = ttk.Frame(body)
    stage_buttons.pack(fill='x', pady=(0, 10))
    for text, mode in [('1. 외곽선 확인', 'recognize'), ('2. 투사 위치 맞추기', 'calibrate'),
                       ('3. 실제 사물에 투사', 'project'), ('수동 왜곡·확산 테스트', 'surface')]:
        button = ttk.Button(stage_buttons, text=text, command=lambda m=mode: launch(m))
        button.pack(side='left', fill='x', expand=True, padx=3, ipady=5)
        buttons.append(button)
    camera_button = ttk.Button(settings_tab, text='카메라 원본으로 배치만 확인', command=lambda: launch('camera'))
    camera_button.pack(fill='x', pady=10, ipady=5)
    buttons.append(camera_button)
    scenario_child = {'process': None}

    def open_scenarios():
        from tkinter import messagebox
        if current['process'] is not None:
            messagebox.showinfo('현재 테스트 종료', '테스트 중지로 현재 카메라·출력을 닫은 뒤 시나리오 작업실을 여세요.', parent=root)
            return
        child = scenario_child['process']
        if child is not None and child.poll() is None:
            messagebox.showinfo('이미 실행 중', '열려 있는 「테이블 시나리오 작업실」 창으로 이동하세요.', parent=root)
            return
        scenario_child['process'] = subprocess.Popen(
            [sys.executable, str(ROOT / 'scenario_console.py')], cwd=ROOT,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0)

    ttk.Label(scenario_tab, text='파일을 한 번에 등록하고 세 시나리오를 실행하세요.',
              font=('맑은 고딕', 14, 'bold'), wraplength=760).pack(anchor='w', pady=(0, 16))
    ttk.Label(scenario_tab, text='① ZIP 불러오기 → 장면별 영상·음성 연결\n'
              '② 초기 / 유능 / 감정 시나리오 선택 → 화면에서 먼저 리허설\n'
              '③ 배치가 준비되면 사물 역할 연결 → 실제 빔 출력\n\n'
              '파일명 규칙은 선택 사항입니다. 자동 연결되지 않은 파일은 목록에서 직접 지정할 수 있습니다.\n'
              '영상·음성이 아직 없어도 임시 표정과 대사로 흐름을 확인할 수 있습니다.',
              wraplength=760, justify='left').pack(anchor='w', pady=(0, 18))
    ttk.Button(scenario_tab, text='시나리오 작업실 열기', command=open_scenarios).pack(anchor='w', ipady=8)
    next_button = ttk.Button(body, text='1단계 시작 · 사물 외곽선 확인', command=request_next)
    next_button.pack(fill='x', ipady=10, pady=(0, 5))
    stop_button = ttk.Button(body, text='테스트 중지 · 출력 닫기', command=stop, state='disabled')
    stop_button.pack(fill='x', pady=(2, 10), ipady=3)
    ttk.Label(body, textvariable=status, wraplength=820).pack(anchor='w', pady=(2, 10))
    ttk.Label(log_tab, text='문제가 생겼을 때 확인하는 실행 기록입니다. 단계 안내는 「테스트 실행」 탭에 있습니다.',
              wraplength=820).pack(anchor='w', pady=(0, 8))
    log_scroll = ttk.Scrollbar(log_tab, orient='vertical')
    log_scroll.pack(side='right', fill='y')
    log = tk.Text(log_tab, wrap='word', state='disabled', font=('맑은 고딕', 9), yscrollcommand=log_scroll.set)
    log.pack(fill='both', expand=True)
    log_scroll.configure(command=log.yview)

    def close():
        if current['process'] is not None:
            closing['value'] = True
            stop()
        else:
            root.destroy()

    root.protocol('WM_DELETE_WINDOW', close)
    show_stage('recognize', '시작 전')
    refresh()
    root.mainloop()
    return 0


def main(argv=None):
    args = parse_args(argv)
    try:
        if args.mode in ('gui', 'scenarios'):
            from scenario_console import main as scenario_main
            return scenario_main(args.unified_argv)
        if args.mode == 'legacy-gui':
            return gui(args)
        if args.mode == 'check':
            return check_environment(args)
        if args.mode == 'recognize':
            return run_recognition_session(args)
        if args.mode == 'camera':
            return camera_view(args) if args.camera_worker else run_camera_session(args)
        return run_pair(args)
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, ImportError) as exc:
        print(f'투사 테스트: {exc}', file=sys.stderr, flush=True)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

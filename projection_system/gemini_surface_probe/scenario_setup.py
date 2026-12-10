"""Shared, portable projection settings and supervised legacy setup workers.

Saved geometry is reusable configuration, never evidence that today's physical
placement has been checked. The controlling UI owns those session-only checks.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import unicodedata
import uuid


ROOT = Path(__file__).resolve().parent
ROLES = ('plant', 'calendar', 'clock', 'tumbler')


def default_setup():
    return {
        'display_index': None, 'device_index': 0, 'camera_width': 1280,
        'fps': 30, 'imgsz': 960, 'confidence': .20,
        'recognition_model': 'broad', 'margin_px': 3,
        'calibration_path': 'setup/calibration.json',
        'marker_box': [.15, .15, .85, .85], 'local_affine': False,
        'role_profiles': {},
    }


def _relative(value):
    if not isinstance(value, str) or not value or '\\' in value or ':' in value or '\x00' in value:
        raise ValueError('위치 보정은 프로젝트 안의 상대 경로여야 합니다.')
    value = unicodedata.normalize('NFC', value)
    path = PurePosixPath(value)
    parts = value.split('/')
    if path.is_absolute() or any(part in ('', '.', '..') or part.endswith((' ', '.')) for part in parts):
        raise ValueError('위치 보정 경로가 프로젝트 밖으로 나갈 수 없습니다.')
    reserved = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?$', re.IGNORECASE)
    if any(reserved.fullmatch(part) or re.search(r'[<>"|?*\x00-\x1f]', part) for part in parts):
        raise ValueError('위치 보정 파일 이름을 확인하세요.')
    if path.suffix.casefold() != '.json':
        raise ValueError('위치 보정 파일은 JSON이어야 합니다.')
    return path


def _bounded_integer(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name}: {low}~{high} 범위의 정수를 입력하세요.')


def validate_setup(value):
    """Return a normalized copy; accept partial settings for old projects."""
    if not isinstance(value, dict):
        raise ValueError('장비·보정 설정 형식이 올바르지 않습니다.')
    result = default_setup()
    unknown = set(value) - set(result)
    if unknown:
        raise ValueError('지원하지 않는 장비·보정 설정입니다: ' + ', '.join(sorted(map(str, unknown))))
    result.update(deepcopy(value))
    if result['display_index'] is not None:
        _bounded_integer(result['display_index'], 1, 32, '프로젝터 화면')
    for name, low, high, label in (
            ('device_index', 0, 32, '카메라 번호'), ('camera_width', 160, 1920, '카메라 폭'),
            ('fps', 1, 30, '카메라 FPS'), ('imgsz', 32, 1920, '인식 크기'),
            ('margin_px', 0, 100, '외곽선 여백')):
        _bounded_integer(result[name], low, high, label)
    if result['imgsz'] % 32:
        raise ValueError('인식 크기는 32의 배수여야 합니다.')
    threshold = result['confidence']
    if type(threshold) not in (int, float) or not math.isfinite(threshold) or not .05 <= threshold <= 1:
        raise ValueError('인식 신뢰도는 0.05~1 사이여야 합니다.')
    result['confidence'] = float(threshold)
    if result['recognition_model'] not in ('broad', 'standard'):
        raise ValueError('지원하지 않는 인식 모델입니다.')
    if type(result['local_affine']) is not bool:
        raise ValueError('작은 면 근사 보정 설정을 확인하세요.')
    result['calibration_path'] = _relative(result['calibration_path']).as_posix()
    box = result['marker_box']
    if (not isinstance(box, (list, tuple)) or len(box) != 4
            or any(type(item) not in (int, float) or not math.isfinite(item) for item in box)):
        raise ValueError('네 점 마커 영역을 확인하세요.')
    left, top, right, bottom = map(float, box)
    if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1
            and right - left >= .02 and bottom - top >= .02):
        raise ValueError('마커 영역은 화면 안에서 폭·높이가 각각 0.02 이상이어야 합니다.')
    result['marker_box'] = [left, top, right, bottom]
    profiles = result['role_profiles']
    if not isinstance(profiles, dict) or any(role not in ROLES for role in profiles):
        raise ValueError('역할별 모양 보정 설정을 확인하세요.')
    if profiles:
        from projection_surface import validate_surface_settings
        for role, profile in profiles.items():
            if (not isinstance(profile, dict) or profile.get('schema') != 'gemini_manual_surface_profile'
                    or type(profile.get('version')) is not int or profile['version'] != 1):
                raise ValueError(f'{role}: 수동 왜곡 보정 형식이 올바르지 않습니다.')
            size = profile.get('projector_size')
            if (not isinstance(size, list) or len(size) != 2
                    or any(type(part) is not int or not 2 <= part <= 8192 for part in size)):
                raise ValueError(f'{role}: 보정 당시 출력 크기를 확인하세요.')
            fingerprint = profile.get('calibration_fingerprint')
            if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
                raise ValueError(f'{role}: 위치 보정 식별값이 올바르지 않습니다.')
            surface = validate_surface_settings(profile.get('surface'))
            if surface['mode'] not in ('grid', 'ripple'):
                raise ValueError(f'{role}: 격자·확산 모양 보정만 저장할 수 있습니다.')
            # Profiles can never carry an assertion of today's physical check.
            profile['physical_alignment_verified'] = False
            profile['surface'] = surface
            if len(json.dumps(profile, allow_nan=False).encode('utf-8')) > 65536:
                raise ValueError(f'{role}: 모양 보정 설정이 너무 큽니다.')
    return result


def get_setup(project):
    if not isinstance(project, dict):
        raise ValueError('시나리오 프로젝트를 확인하세요.')
    return validate_setup(project.get('projection_setup', {}))


def calibration_path(project_path, setup):
    root = Path(project_path).resolve().parent
    relative = _relative(validate_setup(setup)['calibration_path'])
    return _inside_project(root, root / Path(*relative.parts))


def _inside_project(root, candidate):
    target = Path(candidate).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError('위치 보정 경로가 프로젝트 밖을 가리킵니다.') from exc
    return target


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb') as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def import_calibration(source, project_path):
    """Copy a validated calibration into the project; preserve the source.

    Returns its portable project-relative name. An existing different target is
    backed up before replacement. Optional review images with safe sibling names
    are copied for convenience; they are not required by the renderer.
    """
    from projection_render import load_calibration
    source = Path(source).resolve()
    data = load_calibration(source)
    target = calibration_path(project_path, default_setup())
    if source == target:
        return default_setup()['calibration_path']
    encoded = source.read_bytes()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.read_bytes() != encoded:
        backup = _inside_project(Path(project_path).resolve().parent,
                                 target.parent / 'backups' / f'calibration_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.json')
        _atomic_write(backup, target.read_bytes())
    for field in ('camera_image', 'review_image'):
        name = data.get(field)
        if (not isinstance(name, str) or '/' in name or '\\' in name or ':' in name
                or name in ('', '.', '..') or Path(name).suffix.casefold() not in ('.png', '.jpg', '.jpeg')):
            continue
        image_source = (source.parent / name).resolve()
        image_target = (target.parent / name).resolve()
        if image_source.parent != source.parent or image_target.parent != target.parent:
            continue
        if image_source.is_file() and not image_target.exists():
            _atomic_write(image_target, image_source.read_bytes())
    _atomic_write(target, encoded)
    return target.relative_to(Path(project_path).resolve().parent).as_posix()


class SetupProcess:
    """Own exactly one legacy camera/calibration worker and its stop signal."""
    def __init__(self, project_path):
        self.project_path = Path(project_path).resolve()
        self.process = None
        self.stage = None
        self.status = '배치·위치 보정 대기'
        self.log_path = None
        self.stop_file = None
        self.folder = None
        self.last_result = None
        self._log_handle = None
        self._calibration = None
        self._before = None
        self._cancelled = False

    @property
    def active(self):
        return self.process is not None and self.process.poll() is None

    def start(self, stage, settings):
        if self.process is not None:
            if self.active:
                raise ValueError('현재 배치·보정 작업을 먼저 종료하세요.')
            self.poll()
        if stage not in ('layout', 'calibrate'):
            raise ValueError('배치 확인 또는 위치 보정 단계를 선택하세요.')
        checked = validate_setup(settings)
        destination = calibration_path(self.project_path, checked)
        base = _inside_project(self.project_path.parent, self.project_path.parent / 'setup' / 'sessions')
        base.mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix=f'{stage}_{datetime.now():%Y%m%d_%H%M%S}_', dir=base))
        self.stop_file = self.folder / 'stop'
        self.log_path = self.folder / 'worker.log'
        self._calibration = destination
        self._before = destination.read_bytes() if destination.is_file() else None
        self._cancelled = False
        self.last_result = None
        mode = 'camera' if stage == 'layout' else 'calibrate'
        command = [sys.executable, '-u', str(ROOT / 'projector_test.py'), mode,
                   '--device-index', str(checked['device_index']),
                   '--width', str(checked['camera_width']), '--fps', str(checked['fps']),
                   '--imgsz', str(checked['imgsz']), '--confidence', str(checked['confidence']),
                   '--recognition-model', checked['recognition_model'],
                   '--margin-px', str(checked['margin_px']),
                   '--calibration', str(destination), '--stop-file', str(self.stop_file)]
        if checked['display_index'] is not None:
            command += ['--display', str(checked['display_index'])]
        if stage == 'calibrate':
            destination.parent.mkdir(parents=True, exist_ok=True)
            command += ['--overwrite', '--marker-box', *(str(x) for x in checked['marker_box'])]
            if checked['local_affine']:
                command.append('--local-affine')
        self._log_handle = self.log_path.open('w', encoding='utf-8')
        try:
            self.process = subprocess.Popen(command, cwd=ROOT, stdout=self._log_handle,
                                            stderr=subprocess.STDOUT,
                                            env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        except Exception:
            self._log_handle.close()
            self._log_handle = None
            self.process = None
            self.status = '배치·보정 작업을 시작하지 못했습니다.'
            raise
        self.stage = stage
        self.status = ('배치 확인 중 · 사물·빔 기울기·초점을 맞춘 뒤 다음 단계로 이동하세요.' if stage == 'layout'
                       else '네 점 위치 보정 중 · 네 색 마커를 지정하고 S로 저장하세요.')

    def poll(self):
        if self.process is None:
            return None
        code = self.process.poll()
        if code is None:
            return None
        if self._log_handle is not None:
            self._log_handle.close()
            self._log_handle = None
        saved = False
        error = ''
        if self.stage == 'calibrate' and code == 0 and not self._cancelled:
            try:
                from projection_render import load_calibration
                after = self._calibration.read_bytes()
                load_calibration(self._calibration)
                saved = after != self._before
                if not saved:
                    error = '이번 단계에서 새 위치 보정이 저장되지 않았습니다.'
            except (OSError, ValueError, UnicodeError) as exc:
                error = '저장된 위치 보정을 확인할 수 없습니다: ' + str(exc)
        if code != 0 and not self._cancelled:
            error = f'배치·보정 작업이 종료되었습니다 (코드 {code}). 실행 기록을 확인하세요.'
        result = {'stage': self.stage, 'returncode': code, 'calibration_saved': saved,
                  'log_path': str(self.log_path), 'stopped': self._cancelled, 'error': error}
        self.last_result = result
        self.process = None
        self.status = (error or ('위치 보정을 저장했습니다. 실물 정합 확인을 계속하세요.' if saved
                       else '배치·보정 작업을 종료했습니다.'))
        return result

    def stop(self):
        if self.process is None:
            return None
        if self.process.poll() is not None:
            return self.poll()
        self._cancelled = True
        errors = []
        try:
            self.stop_file.touch(exist_ok=True)
        except OSError as exc:
            errors.append(str(exc))
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            from projector_test import OwnedProcesses
            OwnedProcesses.stop_tree(self.process)
        result = self.poll()
        if errors:
            self.status = '중지 신호 기록을 확인하세요: ' + '; '.join(errors)
        return result

    def close(self):
        return self.stop()

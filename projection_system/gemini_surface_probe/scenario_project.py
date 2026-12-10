"""Local scenario packages, storyboard templates and bounded ZIP media import.

ZIPs are collections of media, never executable projects. Only explicit, unique
scene names are connected automatically; the GUI can connect everything else.
All project media paths stay relative to the project directory.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import unicodedata
import uuid
import zipfile


SCHEMA = 'gemini_scenario_project'
VERSION = 1
ROLES = {'plant': '화분', 'calendar': '캘린더', 'clock': '알람시계', 'tumbler': '텀블러'}
SCENARIO_NAMES = {'intro': '사용 초기', 'competence': '사용 중기 · 유능', 'emotion': '사용 중기 · 감정'}
MAX_ENTRIES = 512
MAX_TOTAL_BYTES = 2 * 1024 ** 3
MAX_PROJECT_BYTES = 4 * 1024 ** 2
MAX_COMPRESSION_RATIO = 1000
MEDIA_EXTENSIONS = {
    'video': frozenset(('.mp4', '.mov', '.m4v', '.avi', '.mkv', '.webm')),
    'image': frozenset(('.png', '.jpg', '.jpeg', '.bmp', '.webp', '.tif', '.tiff')),
    'audio': frozenset(('.wav', '.mp3', '.ogg')),
}
FILENAME_HELP = (
    '파일명 규칙은 필수가 아닙니다. 자동 연결하려면 장면 ID와 번호를 앞에 적으세요.\n'
    '예: intro_02_화분_걱정.mp4 + intro_02_화분_걱정.wav\n'
    '한국어도 가능: 초기_02_화분.mp4 / 유능_03_알람시계.wav / 감정_02_텀블러.mp4\n'
    '초기=intro, 유능=competence, 감정=emotion. 번호는 콘티 컷 번호입니다.\n'
    '같은 장면에 영상이나 음성 후보가 두 개 이상이면 자동 연결하지 않습니다.\n'
    '임의 이름도 불러올 수 있으며 장면 목록에서 직접 연결할 수 있습니다.'
)


class ScenarioProjectError(ValueError):
    """An invalid local project or an unusable ZIP media package."""


def _cue(scenario, number, role, kind, title, text, expression='idle', **extra):
    return dict(id=f'{scenario}_{number:02}', role=role, kind=kind, title=title,
                text=text, expression=expression, video=None, audio=None,
                duration_s=4.0, **extra)


def new_project():
    """Return a fresh editable project; no device or filesystem is touched."""
    return {
        'schema': SCHEMA, 'version': VERSION, 'name': '테이블 사물 시나리오',
        'assets': {}, 'idle': {role: {'video': None} for role in ROLES},
        'scenarios': [
            {'id': 'intro', 'name': SCENARIO_NAMES['intro'], 'cues': [
                _cue('intro', 1, None, 'wait', '물주기 상황 준비',
                     '물을 다시 주려는 동작을 준비하고 행동 완료를 누르세요.'),
                _cue('intro', 2, 'plant', 'line', '화분 · 물주기 걱정',
                     '어... 나 이렇게 물 많이 주면 안 되는데', 'worried'),
                _cue('intro', 3, None, 'wait', '사용자 · 놀란 반응',
                     '사용자: “어, 말하네?” 분무를 멈추고 분무기를 내려놓은 뒤 행동 완료를 누르세요.'),
                _cue('intro', 4, 'calendar', 'line', '캘린더 · 자기소개',
                     '반가워. 난 여기 일정 담당.', 'greeting'),
                _cue('intro', 5, 'plant', 'line', '화분 · 자기소개',
                     '잘 부탁해. 나는 일주일에 한 번만 물 주면 돼.', 'shy'),
            ]},
            {'id': 'competence', 'name': SCENARIO_NAMES['competence'], 'cues': [
                _cue('competence', 1, 'calendar', 'line', '캘린더 · 오늘 마감 안내',
                     '오늘 자정 마감이야. 빨리 마무리해서 제출하자', 'urgent'),
                _cue('competence', 2, None, 'wait', '사용자 · 알람 요청',
                     '사용자: “10분 뒤에 제출할게. 알람 맞춰줘!” 요청 후 행동 완료를 누르세요.'),
                _cue('competence', 3, 'clock', 'timer_start', '알람시계 · 10분 타이머 시작',
                     '응, 10분 맞췄어. 얼른 얼른 하자고~!', 'speaking', timer_seconds=600),
                _cue('competence', 4, 'tumbler', 'line', '텀블러 · 물 마시기 권유',
                     '너 바쁜 거 알지만... 물도 좀 마시면서 작업해...', 'worried'),
                _cue('competence', 5, None, 'wait', '사용자 · 물 마시기',
                     '텀블러를 들어 물을 마시고 제자리에 놓은 뒤 행동 완료를 누르세요.'),
                _cue('competence', 6, 'clock', 'timer_end', '알람시계 · 시간 종료 안내',
                     '10분 됐어. 참고문헌 정리부터 하자.', 'alert'),
            ]},
            {'id': 'emotion', 'name': SCENARIO_NAMES['emotion'], 'cues': [
                _cue('emotion', 1, None, 'wait', '사용자 · 커피 고민',
                     '사용자: “저녁인데 커피 마실까 말까?” 커피 스틱을 준비하고 행동 완료를 누르세요.'),
                _cue('emotion', 2, 'tumbler', 'line', '텀블러 · 커피 만류',
                     '안돼... 너.. 오늘은... 정말 일찍 자야 하는데...', 'worried'),
                _cue('emotion', 3, 'calendar', 'line', '캘린더 · 다른 의견',
                     '오늘 너 과제 다 하고 자야 될 것 같은데 커피 한 잔만 더 마셔도 될 것 같아.', 'persuading'),
                _cue('emotion', 4, None, 'wait', '사용자 · 커피 선택',
                     '사용자: “너무 졸려서 과제 못하겠어. 마실게.” 커피 스틱을 뜯은 뒤 행동 완료를 누르세요.'),
                _cue('emotion', 5, 'tumbler', 'line', '텀블러 · 선택 수용',
                     '그러면... 너 대신에 물 많이 마셔야 해...!', 'accepting'),
            ]},
        ],
    }


def _local_path(value):
    if not isinstance(value, (str, os.PathLike)):
        raise ScenarioProjectError('로컬 파일 경로를 선택하세요.')
    raw = str(value)
    normalized = raw.replace('\\', '/')
    if (not raw or normalized.startswith('//') or normalized.startswith('/??/')
            or ('://' in raw)
            or (re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', raw)
                and not re.match(r'^[A-Za-z]:[\\/]', raw))):
        raise ScenarioProjectError('로컬 파일 경로를 선택하세요. 네트워크 경로는 사용할 수 없습니다.')
    try:
        return Path(value).resolve()
    except (OSError, ValueError, RuntimeError) as exc:
        raise ScenarioProjectError('파일 경로를 확인할 수 없습니다.') from exc


def _safe_relative(value):
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ScenarioProjectError('파일 이름이 비어 있거나 너무 깁니다.')
    value = unicodedata.normalize('NFC', value.replace('\\', '/'))
    if value.startswith('/') or any(ord(ch) < 32 for ch in value):
        raise ScenarioProjectError(f'허용하지 않는 파일 경로: {value!r}')
    parts = value.rstrip('/').split('/')
    reserved = re.compile(r'^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)', re.I)
    for part in parts:
        if (part in ('', '.', '..') or part[-1:] in (' ', '.')
                or any(ch in part for ch in ':<>"|?*') or reserved.match(part)):
            raise ScenarioProjectError(f'허용하지 않는 파일 경로: {value!r}')
    return PurePosixPath(*parts)


def _inside(root, relative):
    candidate = (root / Path(*relative.parts)).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError as exc:
        raise ScenarioProjectError('파일 경로가 프로젝트 폴더 밖을 가리킵니다.') from exc
    return candidate


def media_kind(name):
    extension = Path(name).suffix.casefold()
    return next((kind for kind, endings in MEDIA_EXTENSIONS.items() if extension in endings), None)


def validate_project(project):
    """Validate metadata without requiring hardware or currently present files."""
    if (not isinstance(project, dict) or project.get('schema') != SCHEMA
            or type(project.get('version')) is not int or project['version'] != VERSION):
        raise ScenarioProjectError('지원하지 않는 시나리오 프로젝트 형식입니다.')
    if not isinstance(project.get('name'), str) or not 1 <= len(project['name']) <= 200:
        raise ScenarioProjectError('프로젝트 이름을 확인하세요.')
    assets = project.get('assets')
    if not isinstance(assets, dict) or len(assets) > 4096:
        raise ScenarioProjectError('미디어 목록을 확인하세요.')
    for key, asset in assets.items():
        if (not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', key)
                or not isinstance(asset, dict) or not isinstance(asset.get('kind'), str)
                or asset['kind'] not in MEDIA_EXTENSIONS
                or not isinstance(asset.get('name'), str) or not 1 <= len(asset['name']) <= 1024):
            raise ScenarioProjectError('미디어 항목의 이름 또는 종류를 확인하세요.')
        relative = _safe_relative(asset.get('path'))
        if media_kind(str(relative)) != asset['kind']:
            raise ScenarioProjectError('미디어 확장자와 종류가 일치하지 않습니다.')

    def reference(value, kind):
        if value is not None and (not isinstance(value, str) or value not in assets
                or assets[value]['kind'] not in ({'video', 'image'} if kind == 'video' else {'audio'})):
            raise ScenarioProjectError('장면에 연결한 미디어가 없거나 종류가 다릅니다.')

    scenarios = project.get('scenarios')
    if not isinstance(scenarios, list) or len(scenarios) != 3:
        raise ScenarioProjectError('초기·유능·감정의 세 시나리오가 필요합니다.')
    seen_scenarios, seen_cues = set(), set()
    for scenario in scenarios:
        if (not isinstance(scenario, dict) or not isinstance(scenario.get('id'), str)
                or scenario['id'] not in SCENARIO_NAMES
                or scenario['id'] in seen_scenarios or not isinstance(scenario.get('name'), str)
                or not isinstance(scenario.get('cues'), list) or not 1 <= len(scenario['cues']) <= 100):
            raise ScenarioProjectError('시나리오 목록을 확인하세요.')
        seen_scenarios.add(scenario['id'])
        for cue in scenario['cues']:
            if (not isinstance(cue, dict) or not isinstance(cue.get('id'), str)
                    or not re.fullmatch(r'[a-z][a-z0-9_]{1,79}', cue['id']) or cue['id'] in seen_cues
                    or cue.get('role') not in (*ROLES, None)
                    or cue.get('kind') not in ('line', 'wait', 'timer_start', 'timer_end')):
                raise ScenarioProjectError('장면 ID·사물 역할·종류를 확인하세요.')
            seen_cues.add(cue['id'])
            if cue.get('playback_end', 'narration') not in ('narration', 'longest'):
                raise ScenarioProjectError('장면 재생 종료 방식은 narration 또는 longest여야 합니다.')
            for field, limit in (('title', 300), ('text', 10000), ('expression', 100)):
                if not isinstance(cue.get(field), str) or len(cue[field]) > limit:
                    raise ScenarioProjectError(f'장면의 {field} 값을 확인하세요.')
            for field, high in (('duration_s', 3600), ('timer_seconds', 86400)):
                value = cue.get(field, 600 if field == 'timer_seconds' else None)
                if type(value) not in (int, float) or not math.isfinite(value) or not .01 <= value <= high:
                    raise ScenarioProjectError('장면 시간은 유효한 양수여야 합니다.')
            reference(cue.get('video'), 'video')
            reference(cue.get('audio'), 'audio')
    idle = project.get('idle')
    if not isinstance(idle, dict) or set(idle) != set(ROLES):
        raise ScenarioProjectError('네 사물의 대기 표정 설정이 필요합니다.')
    for spec in idle.values():
        if not isinstance(spec, dict):
            raise ScenarioProjectError('대기 표정 설정을 확인하세요.')
        reference(spec.get('video'), 'video')
    if 'projection_setup' in project:
        from scenario_setup import validate_setup
        try:
            validate_setup(project['projection_setup'])
        except (ValueError, TypeError) as exc:
            raise ScenarioProjectError('장비·보정 설정을 확인하세요. ' + str(exc)) from exc
    return project


def save_project(project, path):
    validate_project(project)
    destination = _local_path(path)
    data = json.dumps(project, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
    if len(data) > MAX_PROJECT_BYTES:
        raise ScenarioProjectError('프로젝트 설정 파일이 너무 큽니다.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb') as handle:
            handle.write(data)
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return destination


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ScenarioProjectError(f'프로젝트에 중복된 항목이 있습니다: {key}')
        result[key] = value
    return result


def load_project(path):
    source = _local_path(path)
    try:
        if source.stat().st_size > MAX_PROJECT_BYTES:
            raise ScenarioProjectError('프로젝트 설정 파일이 너무 큽니다.')
        project = json.loads(source.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique_pairs)
        return validate_project(project)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ScenarioProjectError(f'프로젝트를 읽을 수 없습니다: {source.name}') from exc


def resolve_asset(project, project_path, asset_id):
    asset = project.get('assets', {}).get(asset_id)
    if not isinstance(asset, dict):
        raise ScenarioProjectError('연결한 미디어 항목이 없습니다.')
    root = _local_path(project_path).parent
    path = _inside(root, _safe_relative(asset.get('path')))
    if not path.is_file():
        raise ScenarioProjectError(f'미디어 파일이 없습니다: {asset.get("name", asset_id)}')
    return path


def _zip_name(info):
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            korean = name.encode('cp437').decode('cp949')
            if any('\uac00' <= char <= '\ud7a3' for char in korean):
                name = korean
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return unicodedata.normalize('NFC', name)


_ALIASES = {'intro': 'intro', '초기': 'intro', '사용초기': 'intro',
            'competence': 'competence', '유능': 'competence', '중기유능': 'competence',
            'emotion': 'emotion', '감정': 'emotion', '중기감정': 'emotion'}


def cue_id_from_filename(name):
    """Explicit scene prefix only; generic emotion/role filenames stay unmapped."""
    relative = _safe_relative(name)
    stem = unicodedata.normalize('NFKC', relative.stem).casefold()
    match = re.match(r'^(intro|competence|emotion|사용초기|중기유능|중기감정|초기|유능|감정)[ _-]+(\d{1,3})(?:[ _-]|$)', stem)
    if match:
        return f'{_ALIASES[match[1]]}_{int(match[2]):02}'
    parent = relative.parent.name.casefold().replace(' ', '')
    match = re.match(r'^(\d{1,3})(?:[ _-]|$)', stem)
    if parent in _ALIASES and match:
        return f'{_ALIASES[parent]}_{int(match[1]):02}'
    return None


def import_zip(zip_path, project, project_path):
    """Return (new project, report); caller saves after displaying/reviewing it.

    The existing project and assets are never overwritten. A rejected archive
    leaves no partial import. Media decoding remains the playback layer's job.
    """
    validate_project(project)
    source, destination = _local_path(zip_path), _local_path(project_path)
    root = destination.parent
    result = deepcopy(project)
    report = {key: [] for key in ('imported', 'matched', 'unmatched', 'ambiguous', 'preserved', 'skipped', 'warnings')}
    staging = None
    try:
        with zipfile.ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_ENTRIES:
                raise ScenarioProjectError(f'ZIP 항목은 최대 {MAX_ENTRIES}개입니다.')
            total, seen, planned = 0, {}, []
            for info in entries:
                # orig_filename retains an embedded NUL that ZipInfo.filename truncates.
                if '\x00' in info.orig_filename:
                    raise ScenarioProjectError('ZIP 파일 이름에 NUL 문자가 있습니다.')
                name = _zip_name(info)
                relative = _safe_relative(name)
                key = str(relative).casefold()
                mode = info.external_attr >> 16
                file_type = stat.S_IFMT(mode)
                if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise ScenarioProjectError('ZIP의 링크 또는 특수 파일은 허용하지 않습니다.')
                if info.flag_bits & 1:
                    raise ScenarioProjectError('암호화한 ZIP은 풀어서 다시 압축해 주세요.')
                directory = info.is_dir()
                if key in seen and not (directory and seen[key]):
                    raise ScenarioProjectError('ZIP에 대소문자만 다르거나 중복된 파일 이름이 있습니다.')
                seen[key] = directory
                if info.file_size < 0 or info.compress_size < 0:
                    raise ScenarioProjectError('ZIP 파일 크기 정보가 올바르지 않습니다.')
                total += info.file_size
                if total > MAX_TOTAL_BYTES:
                    raise ScenarioProjectError('압축 해제한 전체 크기는 최대 2 GiB입니다.')
                if info.file_size > 1024 ** 2 and info.file_size > max(1, info.compress_size) * MAX_COMPRESSION_RATIO:
                    raise ScenarioProjectError('압축률이 비정상적으로 높은 ZIP입니다.')
                if directory:
                    continue
                kind = media_kind(str(relative))
                if kind is None:
                    report['skipped'].append({'name': name, 'reason': '지원하지 않는 형식 · 실행하지 않음'})
                    continue
                if info.file_size == 0:
                    report['skipped'].append({'name': name, 'reason': '빈 파일'})
                    continue
                planned.append((info, relative, kind))
            for path, is_directory in seen.items():
                for parent in PurePosixPath(path).parents:
                    if str(parent) in seen and not seen[str(parent)]:
                        raise ScenarioProjectError('ZIP의 파일과 폴더 경로가 충돌합니다.')
            if not planned:
                return result, report
            if len(result['assets']) + len(planned) > 4096:
                raise ScenarioProjectError('프로젝트 미디어는 최대 4096개입니다.')
            root.mkdir(parents=True, exist_ok=True)
            assets_root = _inside(root, PurePosixPath('assets'))
            assets_root.mkdir(exist_ok=True)
            token = uuid.uuid4().hex
            staging = assets_root / ('.import_' + token + '.tmp')
            final = assets_root / ('import_' + token)
            staging.mkdir()
            extracted = 0
            for info, relative, kind in planned:
                target = _inside(staging, relative)
                target.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(info) as incoming, target.open('xb') as outgoing:
                    while block := incoming.read(1024 ** 2):
                        written += len(block)
                        extracted += len(block)
                        if written > info.file_size or extracted > MAX_TOTAL_BYTES:
                            raise ScenarioProjectError('압축 해제 크기가 허용 범위를 초과했습니다.')
                        outgoing.write(block)
                if written != info.file_size:
                    raise ScenarioProjectError('ZIP 파일 크기와 압축 해제 결과가 다릅니다.')
                asset_id = 'asset_' + uuid.uuid4().hex
                asset = {'name': str(relative), 'kind': kind,
                         'path': str(PurePosixPath('assets', final.name, *relative.parts))}
                result['assets'][asset_id] = asset
                report['imported'].append({'asset_id': asset_id, 'name': asset['name'], 'kind': kind})
            cues = {cue['id']: cue for scenario in result['scenarios'] for cue in scenario['cues']}
            candidates = {}
            for item in report['imported']:
                cue_id = cue_id_from_filename(item['name'])
                if cue_id not in cues:
                    report['unmatched'].append(item['asset_id'])
                    continue
                if cues[cue_id]['kind'] == 'wait':
                    report['unmatched'].append(item['asset_id'])
                    report['warnings'].append({
                        'asset_id': item['asset_id'], 'cue_id': cue_id,
                        'reason': '사용자 행동 대기 장면은 미디어를 재생하지 않습니다. 발화 장면에 직접 연결하세요.',
                    })
                    continue
                field = 'audio' if item['kind'] == 'audio' else 'video'
                candidates.setdefault((cue_id, field), []).append(item['asset_id'])
            for (cue_id, field), ids in candidates.items():
                if len(ids) > 1:
                    report['ambiguous'].append({'cue_id': cue_id, 'field': field, 'asset_ids': ids})
                elif cues[cue_id].get(field) is not None:
                    report['preserved'].append({'cue_id': cue_id, 'field': field, 'asset_ids': ids})
                else:
                    cues[cue_id][field] = ids[0]
                    report['matched'].append({'cue_id': cue_id, 'field': field, 'asset_id': ids[0]})
            validate_project(result)
            os.replace(staging, final)
            staging = None
            return result, report
    except ScenarioProjectError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError, UnicodeError) as exc:
        raise ScenarioProjectError(f'ZIP을 가져오지 못했습니다: {exc}') from exc
    finally:
        if staging is not None and staging.exists():
            # Only this newly-created staging directory is eligible for rollback.
            resolved = staging.resolve()
            if resolved.parent == _inside(root, PurePosixPath('assets')) and resolved.name.startswith('.import_'):
                shutil.rmtree(resolved)

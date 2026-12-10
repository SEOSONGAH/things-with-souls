"""Persist only the local GUI's selected projection content."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import tempfile


@dataclass(frozen=True)
class ContentSelection:
    effect: str
    media: Path | None = None
    media_slots: dict[str, Path] | None = None


@dataclass(frozen=True)
class PreferenceLoad:
    selection: ContentSelection | None
    message: str
    error: bool = False


def selection_slots(selection):
    slots = dict(selection.media_slots) if selection.media_slots is not None else (
        {'A': selection.media} if selection.media is not None else {})
    if len(slots) > 8 or any(not isinstance(key, str) or key not in 'ABCDEFGH' or len(key) != 1 for key in slots):
        raise ValueError('영상 슬롯은 A부터 H까지 최대 8개만 등록할 수 있습니다.')
    if any(not isinstance(value, Path) for value in slots.values()):
        raise ValueError('영상 슬롯의 파일 경로를 확인하세요.')
    slots = {key: value.resolve() for key, value in sorted(slots.items())}
    primary = selection.media.resolve() if selection.media is not None else None
    if primary is not None and slots.get('A') != primary:
        raise ValueError('기본 미디어와 슬롯 A가 다릅니다. 설정에서 슬롯 A를 다시 선택하세요.')
    if primary is None and slots:
        raise ValueError('먼저 기본 미디어인 슬롯 A를 등록하세요.')
    return slots


def validate_selection(selection):
    if selection.effect not in ('points', 'bands', 'media'):
        raise ValueError('투사할 내용을 먼저 선택하세요.')
    slots = selection_slots(selection)
    if selection.effect == 'media':
        if selection.media is None:
            raise ValueError('투사할 이미지 또는 영상 파일을 선택하세요.')
        from projection_content import ProjectionContent
        for slot, path in slots.items():
            try:
                with ProjectionContent(path):
                    pass
            except (OSError, ValueError) as exc:
                raise ValueError(f'슬롯 {slot} ({path.name}): {exc}') from exc


def load_preferences(path, project_dir):
    path, project_dir = Path(path), Path(project_dir).resolve()
    if not path.exists():
        return PreferenceLoad(ContentSelection('points'), '저장된 내용 설정이 없어 기본 임시 점을 사용합니다.')
    selection = None
    try:
        if path.stat().st_size > 16384:
            raise ValueError('내용 설정 파일이 너무 큽니다.')
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1:
            raise ValueError('내용 설정 파일의 형식 또는 버전을 확인하세요.')
        effect, media = data.get('effect'), data.get('media')
        if effect not in ('points', 'bands', 'media'):
            raise ValueError('저장된 투사 내용 종류를 읽을 수 없습니다.')
        if media is not None and (not isinstance(media, str) or not media.strip()):
            raise ValueError('저장된 미디어 경로를 읽을 수 없습니다.')
        media_path = Path(media) if media is not None else None
        if media_path is not None:
            media_path = (media_path if media_path.is_absolute() else project_dir / media_path).resolve()
        stored_slots = data.get('media_slots')
        media_slots = None
        if 'media_slots' in data:
            if not isinstance(stored_slots, dict):
                raise ValueError('저장된 영상 슬롯 형식을 확인하세요.')
            if len(stored_slots) > 8 or any(slot not in 'ABCDEFGH' or len(slot) != 1 for slot in stored_slots):
                raise ValueError('저장된 영상 슬롯은 A부터 H까지만 사용할 수 있습니다.')
            media_slots = {}
            for slot, stored_path in stored_slots.items():
                if not isinstance(stored_path, str) or not stored_path.strip():
                    raise ValueError(f'슬롯 {slot}의 파일 경로를 확인하세요.')
                value = Path(stored_path)
                media_slots[slot] = (value if value.is_absolute() else project_dir / value).resolve()
        selection = ContentSelection(effect, media_path, media_slots)
        validate_selection(selection)
        return PreferenceLoad(selection, '마지막으로 선택한 투사 내용을 불러왔습니다.')
    except (OSError, ValueError, TypeError) as exc:
        return PreferenceLoad(selection, f'저장한 투사 내용을 사용할 수 없습니다: {exc}\n설정 탭에서 내용을 다시 선택하세요. 임시 점으로 바꾸어 실행하지 않습니다.', True)


def save_preferences(path, selection, project_dir):
    """Validate before replacement; retain the previous preference on failure."""
    path, project_dir = Path(path), Path(project_dir).resolve()
    validate_selection(selection)
    media = selection.media.resolve() if selection.media is not None else None
    if media is not None:
        try:
            stored_media = media.relative_to(project_dir).as_posix()
        except ValueError:
            stored_media = str(media)
    else:
        stored_media = None
    data = {'version': 1, 'effect': selection.effect, 'media': stored_media}
    if selection.media_slots is not None:
        data['media_slots'] = {}
        for slot, value in selection_slots(selection).items():
            try:
                data['media_slots'][slot] = value.relative_to(project_dir).as_posix()
            except ValueError:
                data['media_slots'][slot] = str(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent,
                                         prefix=path.name + '.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_media_library(path, selection):
    """Write a validated per-session snapshot; no process reads mutable GUI state."""
    validate_selection(selection)
    slots = selection_slots(selection)
    if not slots:
        raise ValueError('영상 슬롯 A를 먼저 등록하세요.')
    payload = {'version': 1, 'slots': {key: str(value) for key, value in slots.items()}}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


def read_media_library(path, *, validate_media=True):
    from projection_library import load_media_library
    slots = load_media_library(path)
    selection = ContentSelection('media' if validate_media else 'points', slots.get('A'), slots)
    if validate_media:
        validate_selection(selection)
    else:
        selection_slots(selection)
    if not slots or 'A' not in slots:
        raise ValueError('영상 슬롯 목록에는 기본 슬롯 A가 필요합니다.')
    return dict(sorted(slots.items()))

"""Copy the shared starter into a private working project on its first launch.

An existing project is never updated automatically. Files are published only
after a complete temporary copy, and project.json is published last. A failed
run can resume from identical files without replacing any local content.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

from scenario_project import (ScenarioProjectError, _inside, _safe_relative,
                              load_project, resolve_asset, save_project)


ROOT = Path(__file__).resolve().parent
DEFAULT_STARTER = ROOT / 'scenario_projects' / 'starter' / 'project.json'


def _same_file_content(first, second):
    # filecmp's process cache can hide same-size changes made in rapid succession.
    if not first.is_file() or first.is_symlink() or not second.is_file():
        return False
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open('rb') as left, second.open('rb') as right:
        while True:
            a, b = left.read(1024 * 1024), right.read(1024 * 1024)
            if a != b:
                return False
            if not a:
                return True


def _publish_new(source, destination):
    """Atomically publish a complete same-volume file, without replacing one."""
    try:
        os.link(source, destination)
    except FileExistsError:
        return False
    except OSError:
        # On Windows rename has a no-replace guarantee, and supports filesystems
        # where hard links are unavailable. POSIX rename would overwrite instead.
        if os.name != 'nt':
            raise
        try:
            os.rename(source, destination)
        except FileExistsError:
            return False
    return True


def _starter_files(source_project, project):
    root = source_project.parent.resolve()
    for asset_id in project['assets']:
        resolve_asset(project, source_project, asset_id)
    files, seen = [], set()
    for source in sorted(root.rglob('*')):
        if source.is_symlink() or (hasattr(source, 'is_junction') and source.is_junction()):
            raise ScenarioProjectError('공유 기본자료에는 연결된 폴더나 심볼릭 링크를 넣을 수 없습니다.')
        relative = _safe_relative(source.relative_to(root).as_posix())
        _inside(root, relative)
        key = str(relative).casefold()
        if key in seen:
            raise ScenarioProjectError('공유 기본자료에 대소문자만 다른 중복 경로가 있습니다.')
        seen.add(key)
        if source.is_file() and source != source_project:
            files.append((source, relative))
        elif not source.is_file() and not source.is_dir():
            raise ScenarioProjectError('공유 기본자료의 파일 형식을 확인하세요.')
    return files


def ensure_starter_project(project_path, starter_path=None):
    """Return True only when this call creates the default working project.

    ``project_path`` and ``starter_path`` must belong to separate directories.
    No source media or pre-existing destination file is modified. Existing
    project metadata takes precedence even when it is malformed or the shared
    starter was updated; the normal project loader owns any resulting error.
    """
    destination = Path(project_path).absolute()
    if destination.exists() or destination.is_symlink():
        return False
    source_project = Path(starter_path or DEFAULT_STARTER).resolve()
    project = load_project(source_project)
    source_root, root = source_project.parent, destination.parent.resolve()
    if source_root == root or source_root in root.parents or root in source_root.parents:
        raise ScenarioProjectError('공유 기본자료와 로컬 작업 폴더는 서로 다른 폴더여야 합니다.')
    files = _starter_files(source_project, project)
    root.mkdir(parents=True, exist_ok=True)
    destination = _inside(root, _safe_relative(destination.name))
    if destination.exists():
        return False
    stage = Path(tempfile.mkdtemp(prefix='.starter-copy-', dir=root))
    try:
        staged = []
        for source, relative in files:
            target = _inside(stage, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            staged.append((target, relative))
        for source, relative in staged:
            if destination.exists():
                return False
            target = _inside(root, relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() or target.is_symlink():
                if not _same_file_content(target, source):
                    raise ScenarioProjectError(
                        f'로컬 파일을 덮어쓰지 않았습니다: {relative}. 기존 파일을 확인한 뒤 다시 실행하세요.')
            elif not _publish_new(source, target) and not _same_file_content(target, source):
                raise ScenarioProjectError(f'다른 로컬 파일이 생겨 복사를 중지했습니다: {relative}')
        # Recheck every asset in the final directory before committing metadata.
        for asset_id in project['assets']:
            resolve_asset(project, destination, asset_id)
        staged_project = stage / 'project.json'
        save_project(project, staged_project)
        return _publish_new(staged_project, destination)
    except OSError as exc:
        raise ScenarioProjectError('공유 기본자료 복사를 완료하지 못했습니다. 로컬 파일은 덮어쓰지 않았습니다. 다시 실행하면 이어서 복사합니다.') from exc
    finally:
        resolved = stage.resolve()
        if resolved.parent == root and resolved.name.startswith('.starter-copy-'):
            shutil.rmtree(resolved, ignore_errors=True)

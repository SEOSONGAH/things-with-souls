"""Small, fresh RGB observations from the existing camera-owning process.

``latest.jpg`` is a convenient preview only. Consumers must call
``read_observation``: its committed metadata, two image slots, and digest check
prevent a concurrent writer from pairing an old image with a new timestamp.
"""
from __future__ import annotations

import hashlib
import errno
import json
import math
import os
from pathlib import Path
import re
import time
import uuid

import cv2
import numpy as np

SCHEMA = 'gemini_live_camera_observation'
VERSION = 1
PUBLISH_INTERVAL_S = .2


def _transient_lock(error):
    return (isinstance(error, PermissionError) or getattr(error, 'winerror', None) in (5, 32, 33)
            or error.errno in (errno.EACCES, errno.EPERM, errno.EBUSY))


def _read_bytes(path):
    """Close immediately, and permit atomic replacement while reading on Windows."""
    if os.name != 'nt':
        return path.read_bytes()
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE prevents this
    # observer from locking latest.json or an image slot against os.replace.
    handle = create(str(path), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        close(handle)
        raise
    # The Python descriptor now owns the Windows handle.
    with os.fdopen(descriptor, 'rb') as stream:
        return stream.read()


def _closed_marker(folder, session_id):
    return folder / ('.closed-' + uuid.UUID(session_id).hex)


def _atomic_write(path: Path, data: bytes):
    temporary = path.with_name('.' + path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('xb') as stream:
            stream.write(data)
        for attempt, delay in enumerate((.005, .010, .020, 0.)):
            try:
                os.replace(temporary, path)
                break
            except OSError as exc:
                if attempt == 3 or not _transient_lock(exc):
                    raise
                time.sleep(delay)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            # Cleanup of an owned temporary file must not replace the actual
            # publication error or stop the camera if antivirus holds it briefly.
            pass


class CameraObservationWriter:
    """Publish raw BGR camera frames, at most five times per second.

    There is one writer per observation folder. Images retain the camera's
    pixel dimensions and contain no selection graphics or projected overlays.
    """

    def __init__(self, folder, *, session_id=None):
        self.folder = Path(folder).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.session_id = str(uuid.uuid4()) if session_id is None else str(session_id)
        try:
            uuid.UUID(self.session_id)
        except (ValueError, AttributeError) as exc:
            raise ValueError('카메라 관찰 세션 ID는 UUID여야 합니다.') from exc
        self.sequence = 0
        self._last_published = None
        self._last_attempted = None
        self._metadata = None
        self._closed = False
        self.last_error = ''
        self.dropped_frames = 0

    def publish(self, frame_bgr):
        """Return True for a commit, False if throttled or this frame was dropped.

        File I/O is a best-effort observation side channel. A reader's temporary
        lock must never terminate the process that owns the physical camera.
        """
        if self._closed:
            raise ValueError('카메라 관찰 스트림이 종료되었습니다.')
        monotonic_now = time.monotonic()
        if self._last_attempted is not None and monotonic_now - self._last_attempted < PUBLISH_INTERVAL_S:
            return False
        if (not isinstance(frame_bgr, np.ndarray) or frame_bgr.dtype != np.uint8
                or frame_bgr.ndim != 3 or frame_bgr.shape[2] != 3
                or not 1 <= frame_bgr.shape[0] <= 8192 or not 1 <= frame_bgr.shape[1] <= 8192):
            raise ValueError('관찰 영상은 8비트 BGR 카메라 프레임이어야 합니다.')
        self._last_attempted = monotonic_now
        captured_at = time.time()
        ok, encoded = cv2.imencode('.jpg', frame_bgr, [cv2.IMWRITE_JPEG_QUALITY, 90])
        if not ok:
            raise ValueError('카메라 관찰 영상을 JPEG로 변환할 수 없습니다.')
        image_bytes = encoded.tobytes()
        sequence = self.sequence + 1
        image_file = f'frame-{sequence % 2}.jpg'
        metadata = {'schema': SCHEMA, 'version': VERSION,
                    'session_id': self.session_id, 'sequence': sequence,
                    'captured_at': captured_at,
                    'width': int(frame_bgr.shape[1]), 'height': int(frame_bgr.shape[0]),
                    'image_file': image_file,
                    'image_sha256': hashlib.sha256(image_bytes).hexdigest(), 'closed': False}
        try:
            _atomic_write(self.folder / image_file, image_bytes)
            _atomic_write(self.folder / 'latest.jpg', image_bytes)
            # Metadata is the commit record; it is always replaced last.
            _atomic_write(self.folder / 'latest.json', json.dumps(metadata, allow_nan=False).encode('utf-8'))
        except OSError as exc:
            self.last_error = str(exc)
            self.dropped_frames += 1
            return False
        self.sequence = sequence
        self._metadata = metadata
        self._last_published = monotonic_now
        self.last_error = ''
        return True

    def close(self):
        """Immediately invalidate our last frame without deleting other files."""
        if self._closed:
            return
        self._closed = True
        if self._metadata is None:
            return
        # This unique file is never replaced or opened by a reader, so a lock on
        # latest.json cannot keep a stopped observation falsely fresh.
        try:
            _closed_marker(self.folder, self.session_id).touch(exist_ok=True)
        except OSError as exc:
            self.last_error = str(exc)
        manifest = self.folder / 'latest.json'
        try:
            current = json.loads(_read_bytes(manifest))
        except (OSError, ValueError):
            return
        if isinstance(current, dict) and current.get('session_id') == self.session_id:
            current['closed'] = True
            try:
                _atomic_write(manifest, json.dumps(current, allow_nan=False).encode('utf-8'))
            except OSError as exc:
                self.last_error = str(exc)


def _validate_metadata(metadata, max_age_s):
    if not isinstance(metadata, dict) or metadata.get('schema') != SCHEMA or metadata.get('version') != VERSION:
        raise ValueError('카메라 관찰 정보 형식을 확인할 수 없습니다.')
    if metadata.get('closed') is not False:
        raise ValueError('카메라 관찰 스트림이 종료되었습니다.')
    try:
        uuid.UUID(metadata['session_id'])
    except (KeyError, ValueError, AttributeError, TypeError) as exc:
        raise ValueError('카메라 관찰 세션 정보가 올바르지 않습니다.') from exc
    sequence = metadata.get('sequence')
    if type(sequence) is not int or sequence < 1:
        raise ValueError('카메라 관찰 프레임 순번이 올바르지 않습니다.')
    for key in ('width', 'height'):
        if type(metadata.get(key)) is not int or not 1 <= metadata[key] <= 8192:
            raise ValueError('카메라 관찰 영상 크기가 올바르지 않습니다.')
    if metadata.get('image_file') != f'frame-{sequence % 2}.jpg':
        raise ValueError('카메라 관찰 영상 파일 정보가 올바르지 않습니다.')
    if not re.fullmatch(r'[0-9a-f]{64}', str(metadata.get('image_sha256', ''))):
        raise ValueError('카메라 관찰 영상 검증 정보가 올바르지 않습니다.')
    captured_at = metadata.get('captured_at')
    if type(captured_at) not in (int, float) or not math.isfinite(captured_at):
        raise ValueError('카메라 관찰 시각이 올바르지 않습니다.')
    age = time.time() - captured_at
    if age < -1 or age > max_age_s:
        raise ValueError('최신 카메라 영상이 없습니다. 카메라 연결 또는 정지 상태를 확인하세요.')


def read_observation(folder, max_age_s=2):
    """Return a matching, fresh ``(RGB uint8 image, metadata)`` or ValueError.

    A bounded retry handles publication occurring during the read. No stale
    frame or previous session is returned as a successful fallback.
    """
    if type(max_age_s) not in (int, float) or not math.isfinite(max_age_s) or max_age_s <= 0:
        raise ValueError('카메라 관찰 유효 시간은 양수여야 합니다.')
    folder = Path(folder).resolve()
    manifest = folder / 'latest.json'
    error = '최신 카메라 관찰 영상이 아직 없습니다.'
    for _ in range(3):
        try:
            before = _read_bytes(manifest)
            if len(before) > 8192:
                raise ValueError('카메라 관찰 정보가 너무 큽니다.')
            metadata = json.loads(before)
            _validate_metadata(metadata, max_age_s)
            if _closed_marker(folder, metadata['session_id']).exists():
                raise ValueError('카메라 관찰 스트림이 종료되었습니다.')
            path = (folder / metadata['image_file']).resolve()
            if path.parent != folder or path.stat().st_size > 20 * 1024 * 1024:
                raise ValueError('카메라 관찰 영상 파일을 확인할 수 없습니다.')
            image_bytes = _read_bytes(path)
            if before != _read_bytes(manifest):
                raise ValueError('카메라 관찰 영상이 갱신 중입니다.')
            if hashlib.sha256(image_bytes).hexdigest() != metadata['image_sha256']:
                raise ValueError('카메라 관찰 영상과 프레임 정보가 일치하지 않습니다.')
            bgr = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
            if bgr is None or bgr.shape[:2] != (metadata['height'], metadata['width']):
                raise ValueError('카메라 관찰 영상을 읽을 수 없습니다.')
            _validate_metadata(metadata, max_age_s)
            if _closed_marker(folder, metadata['session_id']).exists():
                raise ValueError('카메라 관찰 스트림이 종료되었습니다.')
            return cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB), metadata
        except (OSError, ValueError, TypeError, cv2.error) as exc:
            error = str(exc)
    raise ValueError('카메라 관찰 영상을 사용할 수 없습니다: ' + error)

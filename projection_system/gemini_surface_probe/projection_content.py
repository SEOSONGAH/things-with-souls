"""Local image/video frames for masked projection; no content means test points.

The renderer owns object clipping and contain-fit placement. This module only
decodes local media into RGB/RGBA arrays. Video is silent and loops by elapsed
monotonic time and recorded FPS rather than by the number of rendering calls.
"""
from __future__ import annotations

import math
from pathlib import Path
import time

import cv2
import numpy as np


_IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.bmp', '.tif', '.tiff', '.webp',
                     '.gif', '.avif', '.jxl', '.jp2', '.j2k', '.ppm', '.pgm',
                     '.pbm', '.pnm', '.pfm', '.hdr', '.exr'}


class ContentError(ValueError):
    """An unusable local content file or video stream."""


def _rgb_frame(frame):
    if (frame is None or frame.dtype != np.uint8 or frame.ndim not in (2, 3)
            or not 1 <= frame.shape[0] <= 8192 or not 1 <= frame.shape[1] <= 8192):
        raise ContentError('Media must decode to an 8-bit image no larger than 8192 pixels per side.')
    if frame.ndim == 2:
        return cv2.cvtColor(frame, cv2.COLOR_GRAY2RGB)
    if frame.shape[2] == 3:
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    if frame.shape[2] == 4:
        return cv2.cvtColor(frame, cv2.COLOR_BGRA2RGBA)
    raise ContentError('Media must have one, three or four color channels.')


class ProjectionContent:
    """Validate immediately, then supply owned RGB/RGBA frames with ``frame``.

    ``path=None`` exposes ``effect='points'`` and returns None. Local still images
    expose ``effect='media'``; local videos must report a finite positive FPS and
    frame count to support deterministic looping. Audio is not played. Time zero
    is the first call to ``frame()``, so output startup does not consume video.
    """
    def __init__(self, path=None):
        self.path = None
        self.effect = 'points'
        self.kind = 'none'
        self.fps = None
        self.frame_count = None
        self._capture = None
        self._frame = None
        self._index = 0
        self._started_at = None
        self._closed = False
        if path is None:
            return
        if '://' in str(path):
            raise ContentError('Choose a local image or video file; network URLs are not supported.')
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise ContentError(f'Content file does not exist: {self.path}')
        try:
            # imdecode supports non-ASCII Windows paths and retains image alpha.
            # Do not use haveImageReader(path): its Windows path handling can
            # reject a valid non-ASCII filename before imdecode receives bytes.
            if self.path.suffix.casefold() in _IMAGE_EXTENSIONS:
                decoded = cv2.imdecode(np.fromfile(self.path, np.uint8), cv2.IMREAD_UNCHANGED)
                self._frame = _rgb_frame(decoded)
                self.kind = 'image'
            else:
                self._capture = cv2.VideoCapture(str(self.path))
                if not self._capture.isOpened():
                    raise ContentError('Cannot open this local video/image format.')
                fps = float(self._capture.get(cv2.CAP_PROP_FPS))
                count = float(self._capture.get(cv2.CAP_PROP_FRAME_COUNT))
                if (not math.isfinite(fps) or not 0 < fps <= 1000
                        or not math.isfinite(count) or count < 1 or count > 2**31 - 1):
                    raise ContentError('Video must report a positive finite FPS and frame count for looping.')
                self.fps, self.frame_count = fps, int(round(count))
                ok, frame = self._capture.read()
                if not ok:
                    raise ContentError('Cannot decode the first video frame.')
                self._frame = _rgb_frame(frame)
                self.kind = 'video'
            self.effect = 'media'
        except (OSError, cv2.error, ValueError) as exc:
            self.close()
            if isinstance(exc, ContentError):
                raise
            raise ContentError(f'Cannot read local media: {exc}') from exc

    def frame(self, now=None):
        if self._closed:
            raise ContentError('Content source has been closed.')
        if self.kind == 'none':
            return None
        if self.kind == 'video':
            moment = time.monotonic() if now is None else float(now)
            if not math.isfinite(moment):
                raise ContentError('Video clock must be finite.')
            if self._started_at is None:
                self._started_at = moment
            elapsed = max(0., moment - self._started_at)
            index = int(math.floor(elapsed * self.fps + 1e-7)) % self.frame_count
            if index != self._index:
                try:
                    # A small skip is cheaper than seeking to an H.264 keyframe.
                    if self._index + 1 < index <= self._index + 5:
                        for _ in range(index - self._index - 1):
                            if not self._capture.grab():
                                raise ContentError('Video decoder could not advance to the requested frame.')
                    elif index != self._index + 1:
                        if not self._capture.set(cv2.CAP_PROP_POS_FRAMES, index):
                            raise ContentError('Video decoder cannot seek for timed looping.')
                    ok, decoded = self._capture.read()
                    if not ok:
                        raise ContentError(f'Cannot decode video frame {index}.')
                    self._frame = _rgb_frame(decoded)
                    self._index = index
                except cv2.error as exc:
                    raise ContentError(f'Video decoding failed: {exc}') from exc
        return self._frame.copy()

    def close(self):
        if self._capture is not None:
            self._capture.release()
            self._capture = None
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

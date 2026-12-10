"""Validated local A-H media slots and shared-clock projection playback."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import time

import cv2

from projection_content import ContentError, ProjectionContent


CONTENT_IDS = frozenset('ABCDEFGH')
MAX_LIBRARY_BYTES = 65536


class MediaLibraryError(ValueError):
    """A malformed media library or a nonlocal/missing file."""


def _local_file(value, *, base=None, label='Media file'):
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise MediaLibraryError(f'{label} must be a nonempty local file path.')
    raw = str(value)
    normalized = raw.replace('\\', '/')
    # Check before touching the filesystem: Windows can otherwise contact a
    # network share while resolving a UNC path, including extended-path forms.
    if normalized.startswith('//') or normalized.startswith('/??/'):
        raise MediaLibraryError(f'{label}: UNC/network paths are not supported.')
    if re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', raw) and not re.match(r'^[A-Za-z]:[\\/]', raw):
        raise MediaLibraryError(f'{label}: URLs and drive-relative paths are not supported.')
    try:
        path = Path(raw)
        if not path.is_absolute() and base is not None:
            path = base / path
        path = path.resolve(strict=True)
        if str(path).replace('\\', '/').startswith('//'):
            raise MediaLibraryError(f'{label}: UNC/network paths are not supported.')
        if not path.is_file():
            raise MediaLibraryError(f'{label} is not a file: {path}')
        return path
    except (OSError, RuntimeError, ValueError) as exc:
        if isinstance(exc, MediaLibraryError):
            raise
        raise MediaLibraryError(f'{label} cannot be read: {raw}') from exc


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise MediaLibraryError(f'Duplicate media-library field: {key}')
        result[key] = value
    return result


def _validated_slots(slots, *, base=None, json_values=False):
    if not isinstance(slots, dict) or len(slots) > 8:
        raise MediaLibraryError('Media-library slots must be an object with at most eight A-H entries.')
    result = {}
    for content_id, value in slots.items():
        if not isinstance(content_id, str) or content_id not in CONTENT_IDS:
            raise MediaLibraryError('Media-library slot IDs must be A through H.')
        if json_values and not isinstance(value, str):
            raise MediaLibraryError(f'Content {content_id} must contain a local file path string.')
        result[content_id] = _local_file(value, base=base, label=f'Content {content_id}')
    return result


def load_media_library(path) -> dict[str, Path]:
    """Read version-1 JSON; resolve relative media paths beside that JSON file.

    No library means no assigned slots. This reads local files only, rejects
    duplicate fields, and validates every path before any decoder is opened.
    """
    if path is None:
        return {}
    source = _local_file(path, label='Media library')
    try:
        if source.stat().st_size > MAX_LIBRARY_BYTES:
            raise MediaLibraryError('Media library exceeds the 64 KiB size limit.')
        data = json.loads(source.read_text(encoding='utf-8-sig'), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MediaLibraryError(f'Cannot read media-library JSON: {source.name}') from exc
    if (not isinstance(data, dict) or set(data) != {'version', 'slots'}
            or type(data['version']) is not int or data['version'] != 1):
        raise MediaLibraryError('Media library must contain version 1 and a slots object.')
    return _validated_slots(data['slots'], base=source.parent, json_values=True)


class MultiContentManager:
    """Open each local source once, then decode only referenced slots per tick.

    Every video shares the first playback tick as its time origin, including
    videos first selected later. Each source retains its own FPS and duration.
    Slot aliases and the default media share one decoder and one frame per tick.
    A failed decoder stays black until restart; other sources keep playing.
    """
    def __init__(self, slots=None, default_path=None):
        self.slots = _validated_slots({} if slots is None else slots)
        self.default_path = (_local_file(default_path, label='Default media')
                             if default_path is not None else None)
        self._sources = {}
        self._failures = {}
        self._started_at = None
        self._cache_moment = None
        self._cache = {}
        self._closed = False
        self.errors = {}
        try:
            paths = ([self.default_path] if self.default_path else []) + list(self.slots.values())
            for path in paths:
                if path not in self._sources:
                    source = ProjectionContent(path)
                    self._sources[path] = source
                    # Prime the public playback clock at zero. The constructor
                    # already decoded frame zero; this performs no extra read.
                    source.frame(now=0.)
        except BaseException:
            self.close()
            raise

    def _moment(self, now):
        if self._closed:
            raise ContentError('Media library has been closed.')
        moment = time.monotonic() if now is None else float(now)
        if not math.isfinite(moment):
            raise ContentError('Media-library clock must be finite.')
        if self._started_at is None:
            self._started_at = moment
        if moment != self._cache_moment:
            self._cache_moment = moment
            self._cache = {}
            self.errors = {}
        return max(0., moment - self._started_at)

    def _frame(self, path, elapsed, content_id):
        if path in self._failures:
            self.errors[content_id] = self._failures[path]
            return None
        if path not in self._cache:
            try:
                self._cache[path] = self._sources[path].frame(now=elapsed)
            except (ContentError, OSError, cv2.error) as exc:
                self._failures[path] = str(exc)
                self.errors[content_id] = str(exc)
                self._cache[path] = None
                self._sources[path].close()
        return self._cache[path]

    def frames(self, content_ids, now=None):
        """Return only requested A-H slots; unknown/unavailable IDs map to None."""
        elapsed = self._moment(now)
        frames = {}
        for content_id in dict.fromkeys(content_ids):
            if content_id not in self.slots:
                frames[content_id] = None
                self.errors[content_id] = f'No local media assigned to content {content_id}.'
            else:
                frames[content_id] = self._frame(self.slots[content_id], elapsed, content_id)
        return frames

    def default_frame(self, now=None):
        """The legacy source is used only for targets without a content ID."""
        elapsed = self._moment(now)
        return (self._frame(self.default_path, elapsed, 'default')
                if self.default_path is not None else None)

    def close(self):
        if not self._closed:
            for source in self._sources.values():
                source.close()
            self._closed = True
            self._cache.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

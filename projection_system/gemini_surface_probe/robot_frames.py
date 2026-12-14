"""Read-only, memory-mapped RGB frames. No color filtering at playback time."""
from functools import lru_cache
import hashlib
import math
from pathlib import Path

import numpy as np


FRAME_DIR = Path(__file__).resolve().parents[1] / '.runtime' / 'robot_frames'


@lru_cache(maxsize=128)
def _digest(path, length, modified_ns, changed_ns):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def digest(path):
    path = Path(path)
    stat = path.stat()
    return _digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def frame_path(path, size):
    return FRAME_DIR / f'v1-{size}-{digest(path)}.npy'


def prepared_frames(path, size):
    """A new or replaced file falls back to the original, unfiltered decoder."""
    try:
        file = frame_path(path, size)
        if not file.is_file():
            return None
        fps = float(file.with_suffix('.fps').read_text(encoding='ascii'))
        frames = np.load(file, mmap_mode='r', allow_pickle=False)
        if (frames.dtype == np.uint8 and frames.shape[1:] == (size, size, 3)
                and len(frames) and math.isfinite(fps) and 0 < fps <= 1000):
            return frames, fps
    except (OSError, ValueError, EOFError, OverflowError):
        pass
    return None

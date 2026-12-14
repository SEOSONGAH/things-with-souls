"""Offline preparation for the original 37 blue-backed files and local replacements.

Run once with the project Python. Originals and calibration data are never edited.
The playback application does not import this module.
"""
import json
import os
from pathlib import Path

import cv2
import numpy as np

from robot_bridge import Audio, ROBOT_DIR
from robot_frames import digest, frame_path, prepared_frames

VIDEO_DIR = ROBOT_DIR / 'videos'
STOCK = json.loads((ROBOT_DIR / 'tools' / 'blue_assets.json').read_text(encoding='utf-8'))


def _chroma(c):
    return np.stack([c[..., 0] * -.169 + c[..., 1] * -.331 + c[..., 2] * .5,
                     c[..., 0] * .5 + c[..., 1] * -.419 + c[..., 2] * -.081], -1)


def _stock_rgb(rgb):
    # Match the original workbench's 320-pixel image exactly, including spill suppression.
    f = rgb.astype(np.float32)
    blue = np.array([60, 126, 254], np.float32)
    d = np.linalg.norm(_chroma(f / 255.) - _chroma(blue[None, None] / 255.), axis=-1)
    a = np.clip((d - .10) / .12, 0, 1)
    f[..., 2] = np.minimum(f[..., 2], np.maximum(f[..., 0], f[..., 1]) + 20 * a)
    return (f * a[..., None]).clip(0, 255).astype(np.uint8)


def prepare(path, size=320):
    path = Path(path)
    name = path.relative_to(VIDEO_DIR).as_posix()
    stock = STOCK.get(name) == digest(path)
    target = frame_path(path, size)
    still = path.suffix.lower() in ('.jpg', '.jpeg', '.png')
    if not still:
        Audio._wav(path)
    if prepared_frames(path, size) is not None:
        print('Ready', name, flush=True)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(f'.{os.getpid()}.part')
    cap = None
    try:
        if still:
            count, fps = 1, 24.
        else:
            cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG, [cv2.CAP_PROP_N_THREADS, 2])
            count, fps = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)), cap.get(cv2.CAP_PROP_FPS)
            if count <= 0 or not 0 < fps <= 1000:
                raise ValueError(f'Invalid metadata for {name}')
        with temp.open('wb') as out:
            np.lib.format.write_array_header_1_0(out, dict(descr='|u1', fortran_order=False,
                                                         shape=(count, size, size, 3)))
            for index in range(count):
                if still:
                    bgr = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
                else:
                    _, bgr = cap.read()
                if bgr is None:
                    raise ValueError(f'Cannot read {name} frame {index}')
                reduced = cv2.resize(bgr, (size, size), interpolation=cv2.INTER_LINEAR if still else cv2.INTER_AREA)
                rgb = cv2.cvtColor(reduced, cv2.COLOR_BGR2RGB)
                out.write(_stock_rgb(rgb) if stock else rgb)
        if frame_path(path, size) != target:
            raise ValueError(f'Source changed during preparation: {name}')
        target.with_suffix('.fps').write_text(str(fps), encoding='ascii')
        temp.replace(target)
        print('Prepared', name, count, 'stock' if stock else 'direct', flush=True)
    finally:
        if cap is not None:
            cap.release()
        temp.unlink(missing_ok=True)


if __name__ == '__main__':
    cv2.setNumThreads(1)
    for file in sorted(VIDEO_DIR.rglob('*')):
        if file.suffix.lower() in ('.jpg', '.jpeg', '.png', '.mp4', '.mov', '.m4v', '.webm'):
            prepare(file)

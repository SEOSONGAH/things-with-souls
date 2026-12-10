"""Owned RGB/RGB-D snapshots and validated, pickle-free RGB-D replay.

XYZ and depth are metres in the color optical frame. Missing measurements stay
missing; this module does not interpolate, align, resize, or infer depth.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path

import numpy as np

from camera import FrameBundle
from rgb_camera import RGBFrame


def has_depth(frame) -> bool:
    """Whether a frame has the calibrated RGB-D bundle contract."""
    return isinstance(frame, FrameBundle)


def _validate_color(color):
    if not isinstance(color, np.ndarray) or color.dtype != np.uint8 or color.ndim != 3 or color.shape[2] != 3:
        raise ValueError('RGB color must be a uint8 H x W x 3 BGR array.')
    if min(color.shape[:2]) < 2:
        raise ValueError('RGB image dimensions must be at least 2 x 2.')


def _validate_frame(frame):
    _validate_color(frame.color_bgr)
    if not isinstance(frame.metadata, dict):
        raise ValueError('Frame metadata must be a dictionary.')
    if not has_depth(frame):
        return
    h, w = frame.color_bgr.shape[:2]
    points, depth = frame.points_m, frame.depth_m
    if not isinstance(points, np.ndarray) or points.shape != (h, w, 3):
        raise ValueError('XYZ must match the original RGB H x W x 3; depth cannot be resized to align it.')
    if not isinstance(depth, np.ndarray) or depth.shape != (h, w):
        raise ValueError('Depth must match the original RGB H x W.')
    if not np.issubdtype(points.dtype, np.floating) or not np.issubdtype(depth.dtype, np.floating):
        raise ValueError('XYZ/depth must be floating-point values in metres, not raw integer depth units.')
    if np.isinf(points).any() or np.isinf(depth).any():
        raise ValueError('Infinite XYZ/depth is invalid; use NaN for missing samples.')
    if np.any(np.isfinite(depth) & (depth < 0)):
        raise ValueError('Depth cannot be negative.')
    valid_depth = np.isfinite(depth) & (depth > 0)
    finite_xyz = np.isfinite(points).all(axis=2)
    valid_xyz = finite_xyz & (points[..., 2] > 0)
    if not np.array_equal(valid_depth, valid_xyz):
        raise ValueError('Depth validity and XYZ validity do not match for the same pixels.')
    invalid_xyz = ~valid_xyz
    # Old synthetic probes use zero depth with all-NaN XYZ. Retain that sentinel
    # faithfully, but reject partially missing coordinates and arbitrary XYZ.
    all_nan = np.isnan(points).all(axis=2)
    all_zero = (points == 0).all(axis=2)
    if np.any(invalid_xyz & ~(all_nan | all_zero)):
        raise ValueError('Missing XYZ must be all NaN or the legacy all-zero sentinel.')
    if not np.allclose(points[..., 2][valid_depth], depth[valid_depth], rtol=1e-5, atol=1e-6):
        raise ValueError('Depth must equal the Z coordinate of the aligned XYZ image in metres.')
    intrinsics = frame.intrinsics
    if not isinstance(intrinsics, dict):
        raise ValueError('RGB-D frame needs color-camera intrinsics.')
    for key in ('fx', 'fy', 'cx', 'cy'):
        try:
            value = float(intrinsics[key])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f'Missing or invalid camera intrinsic {key}.') from exc
        if not np.isfinite(value) or (key in ('fx', 'fy') and value <= 0):
            raise ValueError(f'Camera intrinsic {key} must be finite with positive focal lengths.')
    for key, expected in (('width', w), ('height', h)):
        if key in intrinsics and intrinsics[key] != expected:
            raise ValueError(f'Camera intrinsic {key} does not match the aligned RGB image.')
    distortion = np.asarray(intrinsics.get('distortion', [0] * 8), dtype=float)
    if distortion.ndim != 1 or len(distortion) not in (4, 5, 8, 12, 14) or not np.isfinite(distortion).all():
        raise ValueError('Camera distortion must contain finite OpenCV-order coefficients.')
    units = frame.metadata.get('units', 'm')
    if units not in ('m', 'metres', 'meters'):
        raise ValueError('RGB-D coordinates must be in metres; no implicit unit conversion is performed.')


def copy_frame(frame):
    """Own the analyzed image, XYZ, depth, intrinsics and nested metadata.

    The immutable live SDK projection callable is retained so normals remain
    projected with the matching calibrated camera model after freezing.
    """
    if not isinstance(frame, (RGBFrame, FrameBundle)):
        raise TypeError('Expected RGBFrame or calibrated FrameBundle.')
    _validate_frame(frame)
    if has_depth(frame):
        return FrameBundle(frame.color_bgr.copy(), frame.points_m.copy(), frame.depth_m.copy(),
                           deepcopy(frame.intrinsics), deepcopy(frame.metadata), frame._projector)
    return RGBFrame(frame.color_bgr.copy(), deepcopy(frame.metadata))


def _sha256(path):
    with Path(path).open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def save_rgbd(folder, frame) -> dict:
    """Write exact RGB-D arrays plus calibration; RGB-only frames are refused.

    The caller owns color.png/candidates.json. This creates only frame.npz and
    rgbd_frame.json and will not overwrite an existing snapshot.
    """
    if not has_depth(frame):
        raise ValueError('RGB-only frames do not contain measured depth to save.')
    _validate_frame(frame)
    destination = Path(folder)
    archive, sidecar = destination / 'frame.npz', destination / 'rgbd_frame.json'
    if archive.exists() or sidecar.exists():
        raise FileExistsError('This folder already contains an RGB-D snapshot.')
    record = {'schema_version': 1, 'coordinate_frame': 'color_optical',
              'axes': '+X right, +Y down, +Z forward', 'position_units': 'm',
              'image_size': {'width': frame.color_bgr.shape[1], 'height': frame.color_bgr.shape[0]},
              'intrinsics': deepcopy(frame.intrinsics), 'camera': deepcopy(frame.metadata),
              'frame_file': archive.name, 'arrays': ['color_bgr', 'points_m', 'depth_m'],
              'invalid_samples': 'Preserved as NaN or legacy zero; no interpolation or hole filling.'}
    # Validate metadata serialization before writing either file.
    json.dumps(record, ensure_ascii=False, allow_nan=False)
    destination.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(archive, color_bgr=frame.color_bgr, points_m=frame.points_m, depth_m=frame.depth_m)
    record['frame_sha256'] = _sha256(archive)
    sidecar.write_text(json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    return {'frame_file': archive.name, 'metadata_file': sidecar.name,
            'position_units': 'm', 'coordinate_frame': 'color_optical',
            'frame_sha256': record['frame_sha256']}


def _read_json(path):
    def invalid_constant(value):
        raise ValueError(f'Non-finite JSON number {value} is not supported.')
    record = json.loads(Path(path).read_text(encoding='utf-8'), parse_constant=invalid_constant)
    if not isinstance(record, dict):
        raise ValueError('RGB-D calibration metadata must be a JSON object.')
    return record


def load_rgbd(path) -> FrameBundle:
    """Load a new snapshot or a legacy depth_probe capture folder/frame.npz.

    New snapshots verify the archive hash. Legacy measurements have no hash,
    but still require explicit metre units, color optical calibration and
    aligned array shapes. No SDK or neural model is needed to load either.
    """
    location = Path(path).expanduser()
    archive = location / 'frame.npz' if location.is_dir() else location
    if archive.suffix.casefold() != '.npz' or not archive.is_file():
        raise ValueError(f'Expected a capture folder or existing frame.npz: {path}')
    new_sidecar = archive.parent / 'rgbd_frame.json'
    legacy_sidecar = archive.parent / 'measurement.json'
    if new_sidecar.is_file():
        record = _read_json(new_sidecar)
        if record.get('schema_version') != 1 or record.get('frame_file') != archive.name:
            raise ValueError('Unsupported RGB-D metadata schema or mismatched frame filename.')
        expected = record.get('frame_sha256')
        if not isinstance(expected, str) or _sha256(archive) != expected:
            raise ValueError('RGB-D archive hash mismatch; image/depth/calibration provenance is not verified.')
    elif legacy_sidecar.is_file():
        record = _read_json(legacy_sidecar)
    else:
        raise ValueError('Missing rgbd_frame.json or legacy measurement.json; cannot infer camera calibration.')
    if record.get('position_units') not in ('m', 'metres', 'meters'):
        raise ValueError('Replay must explicitly record metre units.')
    if record.get('coordinate_frame') != 'color_optical':
        raise ValueError('Replay must use the color optical coordinate frame.')
    if not isinstance(record.get('camera'), dict) or not isinstance(record.get('intrinsics'), dict):
        raise ValueError('Replay is missing its camera metadata or color-camera intrinsics.')
    with np.load(archive, allow_pickle=False) as arrays:
        required = {'color_bgr', 'points_m', 'depth_m'}
        if not required.issubset(arrays.files):
            raise ValueError('Replay archive must contain matching color_bgr, points_m and depth_m arrays.')
        frame = FrameBundle(arrays['color_bgr'].copy(), arrays['points_m'].copy(), arrays['depth_m'].copy(),
                            deepcopy(record['intrinsics']), deepcopy(record['camera']))
    _validate_frame(frame)
    image_size = record.get('image_size')
    if image_size is not None and image_size != {'width': frame.color_bgr.shape[1], 'height': frame.color_bgr.shape[0]}:
        raise ValueError('Replay metadata image dimensions differ from the stored RGB-D arrays.')
    return frame

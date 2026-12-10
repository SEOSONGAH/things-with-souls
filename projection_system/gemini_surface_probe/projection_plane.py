"""Validated per-object planar correspondences, independent of artwork warping."""
from __future__ import annotations

import cv2
import numpy as np


def ordered_quad(value, label='면의 네 점'):
    try:
        points = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{label}을 확인하세요.') from exc
    if points.shape != (4, 2) or not np.isfinite(points).all() or (points < 0).any() or (points > 1).any():
        raise ValueError(f'{label}은 화면 안의 네 좌표여야 합니다.')
    edges = np.roll(points, -1, axis=0) - points
    turns = edges[:, 0] * np.roll(edges[:, 1], -1) - edges[:, 1] * np.roll(edges[:, 0], -1)
    if not np.all(turns > 1e-7):
        raise ValueError(f'{label}: 왼쪽 위 → 오른쪽 위 → 오른쪽 아래 → 왼쪽 아래 순서로 지정하세요.')
    return points.tolist()


def _size(value):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(type(v) is not int or not 2 <= v <= 16384 for v in value)):
        raise ValueError('면 보정의 카메라·프로젝터 해상도를 확인하세요.')
    return list(value)


def validate_plane(value, camera_size=None, projector_size=None):
    if not isinstance(value, dict):
        raise ValueError('사물별 면 보정 형식이 올바르지 않습니다.')
    result = {
        'camera_quad_uv': ordered_quad(value.get('camera_quad_uv'), '카메라 앞면'),
        'projector_quad_uv': ordered_quad(value.get('projector_quad_uv'), '프로젝터 대응점'),
        'camera_size': _size(value.get('camera_size')),
        'projector_size': _size(value.get('projector_size')),
    }
    if camera_size is not None and list(camera_size) != result['camera_size']:
        raise ValueError('사물별 면 보정 당시의 카메라 해상도와 다릅니다.')
    if projector_size is not None and list(projector_size) != result['projector_size']:
        raise ValueError('사물별 면 보정 당시의 프로젝터 해상도와 다릅니다.')
    matrix = cv2.getPerspectiveTransform(np.float32(result['camera_quad_uv']),
                                         np.float32(result['projector_quad_uv']))
    if not np.isfinite(matrix).all() or np.linalg.cond(matrix) > 1e8:
        raise ValueError('면 보정의 점들이 너무 가깝거나 일직선입니다. 네 점을 넓게 배치하세요.')
    return result


def plane_homography(value, camera_size=None, projector_size=None):
    plane = validate_plane(value, camera_size, projector_size)
    return cv2.getPerspectiveTransform(np.float32(plane['camera_quad_uv']),
                                       np.float32(plane['projector_quad_uv']))

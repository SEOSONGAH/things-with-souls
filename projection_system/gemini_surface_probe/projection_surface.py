"""Manual planar artwork warping and procedural surface test content.

The destination quad is independent of the recognized silhouette. It changes
artwork coordinates only; the caller must apply the final object mask.
"""
from __future__ import annotations

from functools import lru_cache
import math

import cv2
import numpy as np


def _scalar(value, name, lower, upper):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError(f'{name} must be finite and within {lower}..{upper}.')
    return float(value)


def _pair(value, name):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f'{name} must be a normalized coordinate pair.')
    return [_scalar(v, name, 0, 1) for v in value]


def validate_surface_settings(spec):
    """Return an owned, normalized specification; never repair folded quads."""
    if not isinstance(spec, dict):
        raise ValueError('Surface settings must be an object.')
    quad = spec.get('quad_uv')
    if not isinstance(quad, (list, tuple)) or len(quad) != 4:
        raise ValueError('Surface needs four corners in TL, TR, BR, BL order.')
    quad = [_pair(point, 'quad_uv') for point in quad]
    points = np.asarray(quad, dtype=np.float64)
    edges = np.roll(points, -1, axis=0) - points
    turns = edges[:, 0] * np.roll(edges[:, 1], -1) - edges[:, 1] * np.roll(edges[:, 0], -1)
    if not np.all(turns > 1e-7):
        raise ValueError('Corners must form a non-folded clockwise convex quadrilateral.')
    mode = spec.get('mode', 'grid')
    if mode not in ('grid', 'ripple', 'media', 'markers'):
        raise ValueError('Surface mode must be grid, ripple, media or markers.')
    enabled = spec.get('enabled', True)
    if type(enabled) is not bool:
        raise ValueError('Surface enabled must be boolean.')
    result = {
        'quad_uv': quad,
        'center_uv': _pair(spec.get('center_uv', [.5, .5]), 'center_uv'),
        'aspect': _scalar(spec.get('aspect', 1.), 'aspect', .2, 5.),
        'mode': mode,
        'duration_s': _scalar(spec.get('duration_s', 2.), 'duration_s', .2, 30.),
        'brightness': _scalar(spec.get('brightness', .7), 'brightness', 0., 1.),
        'softness': _scalar(spec.get('softness', .15), 'softness', .01, .5),
        'started_at': _scalar(spec.get('started_at', 0.), 'started_at', 0., 1e15),
        'enabled': enabled,
    }
    if 'plane' in spec:
        from projection_plane import validate_plane
        result['plane'] = validate_plane(spec['plane'])
    return result


def default_surface_settings(mask, *, now=0.):
    """Initial artwork box and interior center from a FULL projector mask."""
    mask = np.asarray(mask)
    if mask.ndim != 2 or min(mask.shape) < 2:
        raise ValueError('Surface default requires a full two-dimensional projector mask.')
    ys, xs = np.nonzero(mask)
    if not len(xs):
        raise ValueError('Cannot create surface controls for an empty object.')
    h, w = mask.shape
    left, right, top, bottom = int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max())
    if right <= left or bottom <= top:
        raise ValueError('Object has no two-dimensional surface area.')
    distances = cv2.distanceTransform((mask != 0).astype(np.uint8), cv2.DIST_L2, 3)
    plateau_y, plateau_x = np.nonzero(distances >= distances.max() * .99)
    index = np.argmin((plateau_x - (left + right) / 2) ** 2 +
                     (plateau_y - (top + bottom) / 2) ** 2)
    center = [(int(plateau_x[index]) - left) / (right - left),
              (int(plateau_y[index]) - top) / (bottom - top)]
    return validate_surface_settings({
        'quad_uv': [[left / (w - 1), top / (h - 1)], [right / (w - 1), top / (h - 1)],
                    [right / (w - 1), bottom / (h - 1)], [left / (w - 1), bottom / (h - 1)]],
        'center_uv': center, 'aspect': float(np.clip((right - left) / (bottom - top), .2, 5.)),
        'mode': 'grid', 'started_at': now,
    })


def _source_size(aspect):
    return ((512, max(2, round(512 / aspect))) if aspect >= 1
            else (max(2, round(512 * aspect)), 512))


@lru_cache(maxsize=32)
def _grid_source(width, height, center):
    image = np.zeros((height, width, 3), np.uint8)
    # RGB colors: subdued straight grid with a circular and crosshair reference.
    grid_width = max(1, round(min(width, height) / 128))
    for u in np.linspace(0, 1, 9):
        x, y = round(u * (width - 1)), round(u * (height - 1))
        cv2.line(image, (x, 0), (x, height - 1), (70, 110, 135), grid_width, cv2.LINE_AA)
        cv2.line(image, (0, y), (width - 1, y), (70, 110, 135), grid_width, cv2.LINE_AA)
    cx, cy = round(center[0] * (width - 1)), round(center[1] * (height - 1))
    radius = max(4, round(min(width, height) * .25))
    cv2.circle(image, (cx, cy), radius, (255, 255, 255), max(3, grid_width * 2), cv2.LINE_AA)
    arm = max(4, round(min(width, height) * .055))
    cv2.line(image, (cx - arm, cy), (cx + arm, cy), (70, 225, 255), max(3, grid_width * 3), cv2.LINE_AA)
    cv2.line(image, (cx, cy - arm), (cx, cy + arm), (70, 225, 255), max(3, grid_width * 3), cv2.LINE_AA)
    image.setflags(write=False)
    return image


@lru_cache(maxsize=32)
def _radial_distance(width, height, center):
    # Equal x/y pixel units in the canonical surface preserve circular waves.
    yy, xx = np.ogrid[:height, :width]
    cx, cy = center[0] * (width - 1), center[1] * (height - 1)
    distance = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2).astype(np.float32)
    distance.setflags(write=False)
    return distance, float(distance.max())


@lru_cache(maxsize=64)
def _brightness_lut(brightness):
    # Keep the original float32 rounding, once per possible channel value.
    table = np.rint(np.arange(256, dtype=np.float32) * brightness).astype(np.uint8)
    table.setflags(write=False)
    return table


def surface_source(spec, *, now, content_frame=None):
    """Canonical RGB texture, before perspective transformation or clipping."""
    return _surface_source(validate_surface_settings(spec), now, content_frame)


def _surface_source(spec, now, content_frame):
    moment = _scalar(now, 'now', 0., 1e15)
    width, height = _source_size(spec['aspect'])
    if not spec['enabled']:
        return np.zeros((height, width, 3), np.uint8)
    center = tuple(spec['center_uv'])
    if spec['mode'] == 'grid':
        source = _grid_source(width, height, center)
    elif spec['mode'] == 'markers':
        source = np.zeros((height, width, 3), np.uint8)
        colors = ((255, 80, 80), (80, 255, 80), (80, 140, 255), (255, 230, 80))
        for point, color in zip(((.12, .12), (.88, .12), (.88, .88), (.12, .88)), colors):
            center_px = (round(point[0] * (width - 1)), round(point[1] * (height - 1)))
            radius = max(4, round(min(width, height) * .023))
            cv2.circle(source, center_px, radius, color, -1, cv2.LINE_AA)
            cv2.circle(source, center_px, max(1, radius // 3), (255, 255, 255), -1)
    elif spec['mode'] == 'ripple':
        distance, radius_max = _radial_distance(width, height, center)
        phase = (max(0., moment - spec['started_at']) % spec['duration_s']) / spec['duration_s']
        radius = radius_max * min(1., phase / .78)
        edge = max(1., radius_max * spec['softness'])
        inside = np.clip((radius - distance) / edge, 0., 1.)
        inside = inside * inside * (3. - 2. * inside)
        fade = min(1., phase / .06) * max(0., min(1., (1. - phase) / .22))
        source = np.rint(inside[..., None] * fade * np.array([70., 225., 255.])).astype(np.uint8)
    else:
        frame = np.asarray(content_frame)
        if (frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] not in (3, 4)
                or not 1 <= frame.shape[0] <= 8192 or not 1 <= frame.shape[1] <= 8192):
            raise ValueError('Surface media requires a uint8 RGB/RGBA frame.')
        if frame.shape[2] == 4:
            frame = ((frame[..., :3].astype(np.uint16) * frame[..., 3:4] + 127) // 255).astype(np.uint8)
        scale = min(width / frame.shape[1], height / frame.shape[0])
        fw, fh = max(1, round(frame.shape[1] * scale)), max(1, round(frame.shape[0] * scale))
        fitted = cv2.resize(frame, (fw, fh), interpolation=cv2.INTER_LINEAR)
        if (fw, fh) == (width, height):
            source = fitted
        else:
            source = np.zeros((height, width, 3), np.uint8)
            x, y = (width - fw) // 2, (height - fh) // 2
            source[y:y + fh, x:x + fw] = fitted
    return cv2.LUT(source, _brightness_lut(spec['brightness']))


@lru_cache(maxsize=64)
def _warp_matrix(quad, output_size, origin, source_size):
    width, height = source_size
    source = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    target = (np.asarray(quad, dtype=np.float64).reshape(4, 2) *
              [output_size[0] - 1, output_size[1] - 1] - np.asarray(origin)).astype(np.float32)
    matrix = cv2.getPerspectiveTransform(source, target)
    if not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-12:
        raise ValueError('Surface perspective mapping is degenerate.')
    return matrix


@lru_cache(maxsize=24)
def _warped_radial_field(quad, output_size, origin, source_size, crop_size, center):
    distance, radius_max = _radial_distance(*source_size, center)
    matrix = _warp_matrix(quad, output_size, origin, source_size)
    # Geometry is fixed while the object is held. Warp its distance field once,
    # then animate a scalar radius instead of warping a fresh RGB texture every
    # frame. A large finite border distance keeps everything outside the quad dark.
    warped = cv2.warpPerspective(distance, matrix, crop_size, flags=cv2.INTER_LINEAR,
                                 borderMode=cv2.BORDER_CONSTANT, borderValue=1e9)
    warped.setflags(write=False)
    return warped, radius_max


def render_surface(spec, inner_mask, *, output_size, origin=(0, 0), now=0., content_frame=None):
    """Warp canonical texture into an object crop and ALWAYS clip at the end.

    ``inner_mask`` is the already inset projected silhouette crop, including
    holes. ``origin`` is its full-projector pixel offset, ``output_size`` W,H.
    """
    spec = validate_surface_settings(spec)
    inner = np.asarray(inner_mask, dtype=bool)
    if inner.ndim != 2:
        raise ValueError('Surface requires a two-dimensional final mask.')
    if not inner.any() or not spec['enabled']:
        return np.zeros((*inner.shape, 3), np.uint8)
    if spec['mode'] == 'ripple':
        moment = _scalar(now, 'now', 0., 1e15)
        distance, radius_max = _warped_radial_field(
            tuple(v for point in spec['quad_uv'] for v in point), tuple(output_size), tuple(origin),
            _source_size(spec['aspect']), (inner.shape[1], inner.shape[0]), tuple(spec['center_uv']))
        phase = (max(0., moment - spec['started_at']) % spec['duration_s']) / spec['duration_s']
        radius = radius_max * min(1., phase / .78)
        inside = np.clip((radius - distance) / max(1., radius_max * spec['softness']), 0., 1.)
        inside *= inside * (3. - 2. * inside)
        inside *= min(1., phase / .06) * max(0., min(1., (1. - phase) / .22)) * spec['brightness']
        result = np.rint(inside[..., None] * np.array([70., 225., 255.], np.float32)).astype(np.uint8)
        result[~inner] = 0
        return result
    source = _surface_source(spec, now, content_frame)
    matrix = _warp_matrix(tuple(v for point in spec['quad_uv'] for v in point),
                          tuple(output_size), tuple(origin), (source.shape[1], source.shape[0]))
    result = cv2.warpPerspective(source, matrix, (inner.shape[1], inner.shape[0]),
                                 flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    result[~inner] = 0
    return result

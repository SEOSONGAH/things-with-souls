"""Validated UDP scene packets and a projector image renderer.

Images and packet coordinates use TOP-LEFT origin (u right, v down). TouchDesigner
adapters must flip the resulting array vertically before copyNumpyArray. The
uncalibrated preview is an image-space visualization, never a projector mapping.
"""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import time

import numpy as np


MAX_PACKET_BYTES = 48000
MAX_VERTICES = 512
MAX_RINGS = 32
MAX_TARGETS = 8
MAX_TOTAL_VERTICES = 2048
CONTENT_IDS = tuple('ABCDEFGH')
DEFAULT_MARKER_BOX = (.15, .15, .85, .85)
MARKER_POINTS = ((.15, .15), (.85, .15), (.85, .85), (.15, .85))
MARKER_COLORS = ((255, 60, 60), (60, 255, 60), (60, 110, 255), (255, 230, 60))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def marker_points_from_box(box=DEFAULT_MARKER_BOX):
    """Four projector points, clockwise from top-left, in normalized units.

    The renderer and camera calibration must use the same box. A smaller box
    changes the projected correspondences; it does not change output scaling.
    """
    if (not isinstance(box, (tuple, list)) or len(box) != 4
            or not all(_number(value) and 0 <= value <= 1 for value in box)):
        raise ValueError('Marker box must be four finite normalized values: left top right bottom.')
    left, top, right, bottom = (float(value) for value in box)
    if right - left < .02 - 1e-12 or bottom - top < .02 - 1e-12:
        raise ValueError('Marker box width and height must each be at least 0.02.')
    return [[left, top], [right, top], [right, bottom], [left, bottom]]


def _pair(value, *, normalized=True):
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError('Expected a coordinate pair.')
    if not all(_number(v) for v in value):
        raise ValueError('Coordinates must be finite numbers.')
    if normalized and any(v < 0 or v > 1 for v in value):
        raise ValueError('Normalized coordinates must lie within 0..1.')
    return [float(v) for v in value]


def _size(value):
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or any(type(v) is not int or not 2 <= v <= 8192 for v in value)):
        raise ValueError('Image dimensions must be integers between 2 and 8192.')
    return list(value)


def _vector_or_none(value):
    if value is None:
        return
    if not isinstance(value, list) or len(value) != 3 or not all(_number(v) for v in value):
        raise ValueError('XYZ and normals must be finite triples or null.')


def _decode_packet(raw):
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise ValueError('Packet must contain UTF-8 bytes.')
    if not 1 <= len(raw) <= MAX_PACKET_BYTES:
        raise ValueError('Packet size is outside the protocol limit.')
    data = json.loads(bytes(raw).decode('utf-8'), parse_constant=lambda x: (_ for _ in ()).throw(ValueError('Nonfinite JSON.')))
    if (not isinstance(data, dict) or data.get('schema') != 'gemini_td_projection'
            or type(data.get('version')) is not int or data.get('version') not in (1, 2)):
        raise ValueError('Unsupported projection packet schema.')
    session = data.get('session_id')
    if not isinstance(session, str) or not 1 <= len(session) <= 128:
        raise ValueError('Invalid sender session ID.')
    if type(data.get('sequence')) is not int or not 0 <= data['sequence'] <= 2**63 - 1:
        raise ValueError('Invalid packet sequence.')
    if not _number(data.get('sent_at_unix')):
        raise ValueError('Invalid sender timestamp.')
    source = data.get('source')
    if not isinstance(source, dict):
        raise ValueError('Missing source image metadata.')
    _size([source.get('width'), source.get('height')])
    if any(type(source.get(key)) is not bool for key in ('held', 'static', 'depth_used')):
        raise ValueError('Source mode flags must be boolean.')
    if not isinstance(data.get('reason'), str) or len(data['reason']) > 500:
        raise ValueError('Invalid target-state reason.')
    if data['version'] == 1:
        if 'target' not in data:
            raise ValueError('Target must be present, using null when unavailable.')
        targets = [] if data['target'] is None else [data['target']]
    else:
        if 'target' in data:
            raise ValueError('Version 2 uses targets only; a target field is not allowed.')
        targets = data.get('targets')
        if not isinstance(targets, list) or len(targets) > MAX_TARGETS:
            raise ValueError(f'Version 2 targets must be a list with at most {MAX_TARGETS} objects.')
    ids, total_vertices = set(), 0
    for target in targets:
        total_vertices += _validate_target(target)
        if target['id'] in ids:
            raise ValueError('Target IDs must be unique within a scene.')
        ids.add(target['id'])
        if total_vertices > MAX_TOTAL_VERTICES:
            raise ValueError('Too many total contour vertices in the scene.')
    return data


def packet_targets(packet):
    """Read targets from an already validated v1 or v2 scene without copying."""
    if packet is None:
        return []
    if packet['version'] == 2:
        return packet['targets']
    return [] if packet['target'] is None else [packet['target']]


def _validate_target(target):
    """Validate one unchanged v1-shaped target and return its vertex count."""
    if not isinstance(target, dict):
        raise ValueError('Invalid target object.')
    if type(target.get('id')) is not int or target['id'] < 0:
        raise ValueError('Invalid target ID.')
    if 'content_id' in target and target['content_id'] not in CONTENT_IDS:
        raise ValueError('Target content_id must be one of A through H.')
    if not isinstance(target.get('label'), str) or len(target['label']) > 200:
        raise ValueError('Invalid target label.')
    if not _number(target.get('confidence')) or not 0 <= target['confidence'] <= 1:
        raise ValueError('Invalid target confidence.')
    if target.get('region') not in ('body', 'object'):
        raise ValueError('Invalid target region.')
    rings = target.get('contours')
    if not isinstance(rings, list) or not 1 <= len(rings) <= MAX_RINGS:
        raise ValueError('Invalid contour count.')
    vertices = 0
    external_count = 0
    for ring in rings:
        if not isinstance(ring, dict) or type(ring.get('hole')) is not bool:
            raise ValueError('Contour hole flag must be boolean.')
        points = ring.get('points')
        if not isinstance(points, list) or len(points) < 3:
            raise ValueError('A contour needs at least three vertices.')
        vertices += len(points)
        if vertices > MAX_VERTICES:
            raise ValueError('Too many contour vertices.')
        for point in points:
            _pair(point)
        polygon = np.asarray(points, dtype=float)
        area = abs(np.dot(polygon[:, 0], np.roll(polygon[:, 1], 1))
                   - np.dot(polygon[:, 1], np.roll(polygon[:, 0], 1)))
        if area < 1e-10:
            raise ValueError('Degenerate contour.')
        external_count += not ring['hole']
    if not external_count:
        raise ValueError('Target needs an external contour.')
    bbox = target.get('bbox_uv')
    if not isinstance(bbox, list) or len(bbox) != 4:
        raise ValueError('Invalid target bounding box.')
    _pair(bbox[:2]); _pair(bbox[2:])
    if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
        raise ValueError('Degenerate target bounding box.')
    _pair(target.get('center_uv'))
    candidates = target.get('candidates')
    if not isinstance(candidates, dict) or set(candidates) - {'L', 'C', 'R'}:
        raise ValueError('Invalid candidate map.')
    for candidate in candidates.values():
        if not isinstance(candidate, dict):
            raise ValueError('Invalid candidate record.')
        _pair(candidate.get('uv'))
        _vector_or_none(candidate.get('point_m'))
        _vector_or_none(candidate.get('normal'))
        for field in ('depth_valid', 'surface_valid', 'normal_valid'):
            if type(candidate.get(field)) is not bool:
                raise ValueError('Candidate validity flags must be boolean.')
        if candidate['depth_valid'] and (candidate.get('point_m') is None or candidate['point_m'][2] <= 0):
            raise ValueError('Valid depth needs a measured positive Z.')
        if candidate['normal_valid'] and candidate.get('normal') is None:
            raise ValueError('Valid normal needs a measured normal.')
    return vertices


class PacketState:
    """Latest validated packet; missing heartbeats expire instead of freezing light."""
    def __init__(self, timeout_s=2.0):
        if not _number(timeout_s) or timeout_s <= 0:
            raise ValueError('Packet timeout must be finite and positive.')
        self.timeout_s = float(timeout_s)
        self._packet = None
        self._received_at = None
        self._retired_sessions = set()
        self.last_error = ''
        self.render_status = 'waiting_packet'
        self._render_cache = None
        self._effect_cache = None
        self._bounds_cache = None
        self._surface_cache = None
        self._last_render_bounds = None
        # Separate v2 per-object states retain existing single-target geometry
        # and effect caches. Removing an object drops its state immediately.
        self._target_render_states = {}

    def accept(self, raw, now=None):
        try:
            moment = time.monotonic() if now is None else float(now)
            if not math.isfinite(moment):
                raise ValueError('Invalid receive clock.')
            packet = _decode_packet(raw)
            session = packet['session_id']
            if session in self._retired_sessions:
                raise ValueError('Packet belongs to a retired sender session.')
            if self._packet is not None:
                if session == self._packet['session_id']:
                    if packet['sequence'] <= self._packet['sequence']:
                        raise ValueError('Out-of-order or repeated packet.')
                else:
                    self._retired_sessions.add(self._packet['session_id'])
                    # Sender restarts are unusual; bound state under malformed traffic.
                    if len(self._retired_sessions) > 128:
                        self._retired_sessions = {self._packet['session_id']}
            if (self._packet is not None and self._packet['session_id'] != session
                    or packet['version'] != 2):
                self._target_render_states.clear()
            else:
                active_ids = {target['id'] for target in packet_targets(packet)}
                self._target_render_states = {key: value for key, value in self._target_render_states.items()
                                              if key in active_ids}
            if packet['version'] == 2:
                self._render_cache = self._effect_cache = None
                self._bounds_cache = None
            self._packet = packet
            self._received_at = moment
            self.last_error = ''
            return True
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError) as exc:
            self.last_error = str(exc)
            return False

    @property
    def packet(self):
        return deepcopy(self._packet)

    @property
    def status(self):
        return self.status_at()

    def status_at(self, now=None):
        moment = time.monotonic() if now is None else float(now)
        if self._packet is None:
            return 'waiting_packet'
        if not math.isfinite(moment) or moment - self._received_at > self.timeout_s:
            return 'stale'
        if not packet_targets(self._packet):
            return 'no_target'
        return 'held' if self._packet['source']['held'] else 'live'

    def current(self, now=None):
        return self.packet if self.status_at(now) in ('held', 'live') else None

    def visible(self, now=None):
        return self.status_at(now) in ('held', 'live')


def _transform(points, homography):
    points = np.asarray(points, dtype=np.float64)
    homogenous = np.column_stack((points, np.ones(len(points)))) @ homography.T
    if np.any(np.abs(homogenous[:, 2]) < 1e-9):
        raise ValueError('Homography crosses a projective singularity.')
    # A pole inside a polygon cannot be rendered by connecting transformed corners.
    if np.min(homogenous[:, 2]) < 0 < np.max(homogenous[:, 2]):
        raise ValueError('Homography changes sign inside the target.')
    result = homogenous[:, :2] / homogenous[:, 2, None]
    if not np.isfinite(result).all() or np.max(np.abs(result)) > 1e4:
        raise ValueError('Homography produces invalid coordinates.')
    return result


def validate_calibration(data, camera_size=None, projector_size=None):
    """Validate an explicit planar mapping or a bounded local affine approximation."""
    if (not isinstance(data, dict) or data.get('schema') != 'gemini_projector_calibration'
            or type(data.get('version')) is not int or data.get('version') != 1 or data.get('coords_top_left') is not True
            or data.get('method') not in ('manual_four_point_planar', 'manual_four_point_local_affine')):
        raise ValueError('Unsupported projector calibration.')
    local = data['method'] == 'manual_four_point_local_affine'
    camera = _size(data.get('camera_size'))
    projector = _size(data.get('projector_size'))
    if camera_size is not None and _size(camera_size) != camera:
        raise ValueError('Camera image size differs from calibration.')
    if projector_size is not None and _size(projector_size) != projector:
        raise ValueError('Projector output size differs from calibration.')
    matrix = np.asarray(data.get('homography_camera_to_projector'), dtype=np.float64)
    if matrix.shape != (3, 3) or not np.isfinite(matrix).all():
        raise ValueError('Invalid homography matrix.')
    scale = float(np.max(np.abs(matrix)))
    if scale <= 0 or np.linalg.cond(matrix / scale) > 1e10:
        raise ValueError('Homography is singular or ill-conditioned.')
    if local and (data.get('scope') != 'local_approximation'
                  or abs(matrix[2, 2]) < 1e-12
                  or not np.allclose(matrix[2, :2] / matrix[2, 2], 0., rtol=0., atol=1e-12)):
        raise ValueError('Local approximation requires an affine matrix and explicit local scope.')
    _transform(((0., 0.), (1., 0.), (1., 1.), (0., 1.)), matrix)
    source = data.get('source_points_uv')
    output = data.get('projector_points_uv')
    if not isinstance(source, list) or len(source) != 4 or not isinstance(output, list) or len(output) != 4:
        raise ValueError('Calibration must contain four corresponding points.')
    for point in source + output:
        _pair(point)
    projected = _transform(source, matrix)
    if local:
        quality = data.get('quality')
        residual = float(np.max(np.linalg.norm((projected - np.asarray(output))
                                               * (np.asarray(projector) - 1), axis=1)))
        if (not isinstance(quality, dict) or quality.get('accuracy_verified') is not False
                or not _number(quality.get('fit_max_error_projector_px'))
                or not math.isclose(quality['fit_max_error_projector_px'], residual,
                                    rel_tol=1e-6, abs_tol=1e-6)):
            raise ValueError('Local approximation must retain its measured fit residual and unverified accuracy.')
    elif np.max(np.linalg.norm(projected - np.asarray(output), axis=1)) > .005:
        raise ValueError('Homography disagrees with its recorded correspondences.')
    # Four points need to span a real surface area, not a line or a self-crossing quad.
    for points in (source, output):
        points = np.asarray(points)
        edges = np.roll(points, -1, axis=0) - points
        next_edges = np.roll(edges, -1, axis=0)
        turns = edges[:, 0] * next_edges[:, 1] - edges[:, 1] * next_edges[:, 0]
        if not (np.all(turns > 1e-6) or np.all(turns < -1e-6)):
            raise ValueError('Calibration points must describe a convex, ordered quadrilateral.')
    if local:
        support = data.get('support_polygon_uv')
        if not isinstance(support, list) or len(support) != 4:
            raise ValueError('Local approximation requires a four-point support polygon.')
        support = np.asarray([_pair(point) for point in support])
        support_edges = np.roll(support, -1, axis=0) - support
        support_turns = (support_edges[:, 0] * np.roll(support_edges[:, 1], -1)
                         - support_edges[:, 1] * np.roll(support_edges[:, 0], -1))
        if not (np.all(support_turns > 1e-6) or np.all(support_turns < -1e-6)):
            raise ValueError('Local support must be a convex, ordered quadrilateral.')
        source = np.asarray(source)
        source_edges = np.roll(source, -1, axis=0) - source
        offsets = support[None, :, :] - source[:, None, :]
        sides = source_edges[:, None, 0] * offsets[..., 1] - source_edges[:, None, 1] * offsets[..., 0]
        if not (np.all(sides >= -1e-9) or np.all(sides <= 1e-9)):
            raise ValueError('Local support must remain inside the observed calibration patch.')
    return json.loads(json.dumps(data, allow_nan=False))


def load_calibration(path, camera_size=None, projector_size=None):
    path = Path(path)
    if path.stat().st_size > 65536:
        raise ValueError('Calibration file is unexpectedly large.')
    return validate_calibration(json.loads(path.read_text(encoding='utf-8')), camera_size, projector_size)


def _polygon_mask(points, width, height):
    """Even-odd scanline fill at pixel centers, clipped to the output rectangle."""
    polygon = np.asarray(points, dtype=np.float64) * [width - 1, height - 1]
    mask = np.zeros((height, width), dtype=bool)
    first = max(0, int(math.ceil(float(polygon[:, 1].min()))))
    last = min(height - 1, int(math.floor(float(polygon[:, 1].max()))))
    start = polygon
    end = np.roll(polygon, -1, axis=0)
    for row in range(first, last + 1):
        crosses = ((start[:, 1] <= row) & (end[:, 1] > row)) | ((end[:, 1] <= row) & (start[:, 1] > row))
        a, b = start[crosses], end[crosses]
        intersections = np.sort(a[:, 0] + (row - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1]))
        for left, right in zip(intersections[::2], intersections[1::2]):
            x0 = max(0, int(math.ceil(float(left))))
            x1 = min(width - 1, int(math.floor(float(right))))
            if x1 >= x0:
                mask[row, x0:x1 + 1] = True
    return mask


def _mapped_target_mask(target, width, height, homography, support=None):
    """The one silhouette rasterizer used by rendering and manual controls."""
    mask = np.zeros((height, width), dtype=bool)
    transformed = [(_transform(ring['points'], homography), ring['hole'])
                   for ring in target['contours']]
    for points, hole in transformed:
        if not hole:
            mask |= _polygon_mask(points, width, height)
    for points, hole in transformed:
        if hole:
            mask &= ~_polygon_mask(points, width, height)
    if support is not None:
        mask &= _polygon_mask(_transform(support, homography), width, height)
    return mask


def _plane_target_mask(packet, target, width, height, plane):
    """Clip the observed camera contour to the chosen face BEFORE transforming.

    This avoids extrapolating the local plane to a calendar's rear stand or
    other surfaces. Holes and the final inward margin remain black.
    """
    import cv2
    from projection_plane import validate_plane, plane_homography
    cw, ch = packet['source']['width'], packet['source']['height']
    checked = validate_plane(plane, [cw, ch], [width, height])
    camera_mask = _mapped_target_mask(target, cw, ch, np.eye(3), checked['camera_quad_uv'])
    matrix = (np.diag([width - 1., height - 1., 1.]) @ plane_homography(checked)
              @ np.diag([1. / (cw - 1), 1. / (ch - 1), 1.]))
    mask = cv2.warpPerspective(camera_mask.astype(np.uint8), matrix, (width, height),
                               flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT,
                               borderValue=0).astype(bool)
    return mask & _polygon_mask(checked['projector_quad_uv'], width, height)


def projected_target_mask(packet, target, width, height, calibration=None, preview=False,
                          surface_spec=None):
    """Return the full projector silhouette for a current validated target.

    Manual artwork controls must reuse this mask rather than changing the
    silhouette or constructing a second, approximately equivalent mapping.
    """
    _size([width, height])
    homography, support = np.eye(3), None
    if not preview:
        if calibration is None:
            raise ValueError('Projector silhouette requires camera/projector calibration.')
        checked = validate_calibration(calibration,
            [packet['source']['width'], packet['source']['height']], [width, height])
        homography = np.asarray(checked['homography_camera_to_projector'], dtype=float)
        if checked['method'] == 'manual_four_point_local_affine':
            support = checked['support_polygon_uv']
    if not preview and surface_spec is not None and 'plane' in surface_spec:
        return _plane_target_mask(packet, target, width, height, surface_spec['plane'])
    return _mapped_target_mask(target, width, height, homography, support)


def calibration_pattern(width=1280, height=720, marker_box=DEFAULT_MARKER_BOX):
    _size([width, height])
    points = marker_points_from_box(marker_box)
    image = np.zeros((height, width, 4), np.uint8)
    image[..., 3] = 255
    spacing = min((points[1][0] - points[0][0]) * (width - 1),
                  (points[2][1] - points[1][1]) * (height - 1))
    radius = min(max(5, round(min(width, height) * .018)), max(1, int(spacing * .18)))
    for index, (point, color) in enumerate(zip(points, MARKER_COLORS)):
        cx, cy = np.rint(np.asarray(point) * [width - 1, height - 1]).astype(int)
        image[max(0, cy-radius):min(height, cy+radius+1), max(0, cx-radius):min(width, cx+radius+1), :3] = color
        image[cy, max(0, cx-radius):min(width, cx+radius+1), :3] = 255
        image[max(0, cy-radius):min(height, cy+radius+1), cx, :3] = 255
        # One to four small ticks below the marker encode the order without fonts.
        tick_y = min(height - 3, cy + radius + 5)
        for tick in range(index + 1):
            tick_x = cx - index * 4 + tick * 8
            image[tick_y:tick_y+3, max(0, tick_x-1):min(width, tick_x+2), :3] = color
    return image


def _inset_mask(mask, margin):
    """Conservative square erosion: even diagonal edges retain a dark margin.

    Pixels beyond the output image count as exterior. An integral image keeps
    work independent of the requested margin instead of shifting once per px.
    """
    if margin == 0:
        return mask.copy()
    if not mask.any() or min(mask.shape) <= margin * 2:
        return np.zeros_like(mask)
    padded = np.pad(mask.astype(np.int32), margin)
    summed = np.pad(padded, ((1, 0), (1, 0))).cumsum(0, dtype=np.int32).cumsum(1, dtype=np.int32)
    size = margin * 2 + 1
    counts = (summed[size:, size:] - summed[:-size, size:]
              - summed[size:, :-size] + summed[:-size, :-size])
    return counts == size * size


def _points_image(mask, radius, margin):
    """Up to five fixed disks; require every whole disk to fit inside the inset."""
    inner = _inset_mask(mask, margin)
    centers = _inset_mask(inner, radius)
    ys, xs = np.nonzero(centers)
    result = np.zeros((*mask.shape, 3), np.uint8)
    if not len(xs):
        return result
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    available = np.ones(len(xs), dtype=bool)
    anchors = ((.5, .5), (.15, .15), (.85, .15), (.85, .85), (.15, .85))
    spacing_squared = (radius * 2 + max(2, margin)) ** 2
    for index, (u, v) in enumerate(anchors):
        if not available.any():
            break
        distances = (xs - (x0 + u * (x1 - x0))) ** 2 + (ys - (y0 + v * (y1 - y0))) ** 2
        chosen = int(np.argmin(np.where(available, distances, np.inf)))
        cx, cy = int(xs[chosen]), int(ys[chosen])
        left, right = max(0, cx - radius), min(mask.shape[1], cx + radius + 1)
        top, bottom = max(0, cy - radius), min(mask.shape[0], cy + radius + 1)
        yy, xx = np.ogrid[top:bottom, left:right]
        disk = (xx - cx) ** 2 + (yy - cy) ** 2 <= radius ** 2
        color = (255, 255, 255) if index == 0 else (70, 225, 255)
        result[top:bottom, left:right][disk] = color
        available &= (xs - cx) ** 2 + (ys - cy) ** 2 >= spacing_squared
    # Keep clipping as a final invariant even if point placement later changes.
    result[~inner] = 0
    return result


def _media_image(frame, mask, inner):
    """Contain-fit RGB/RGBA in the projected mask's axis-aligned bounding box.

    Preserve the content aspect ratio and center it with black letterboxing;
    sample nearest source pixel and composite alpha onto black. This is a 2D
    output-space fit, not perspective rectification of the supplied artwork.
    Finally clip to the same inset object mask, including every hole.
    """
    source = np.asarray(frame)
    if (source.dtype != np.uint8 or source.ndim != 3 or source.shape[2] not in (3, 4)
            or not 1 <= source.shape[0] <= 8192 or not 1 <= source.shape[1] <= 8192):
        raise ValueError('Content must be a uint8 RGB or RGBA image, at most 8192 pixels per side.')
    output = np.zeros((*mask.shape, 3), np.uint8)
    ys, xs = np.nonzero(mask)
    if not len(xs) or not inner.any():
        return output
    left, top = int(xs.min()), int(ys.min())
    box_width, box_height = int(xs.max() - left + 1), int(ys.max() - top + 1)
    source_height, source_width = source.shape[:2]
    scale = min(box_width / source_width, box_height / source_height)
    fit_width = min(box_width, max(1, int(round(source_width * scale))))
    fit_height = min(box_height, max(1, int(round(source_height * scale))))
    left += (box_width - fit_width) // 2
    top += (box_height - fit_height) // 2
    source_x = np.minimum(source_width - 1, ((np.arange(fit_width) + .5) * source_width / fit_width).astype(int))
    source_y = np.minimum(source_height - 1, ((np.arange(fit_height) + .5) * source_height / fit_height).astype(int))
    sampled = source[source_y[:, None], source_x[None, :]]
    if source.shape[2] == 4:
        sampled = ((sampled[..., :3].astype(np.uint16) * sampled[..., 3:4] + 127) // 255).astype(np.uint8)
    # The rest of the frame is already black. Clip only the painted rectangle;
    # scanning every black projector pixel each video frame is unnecessary.
    painted = output[top:top + fit_height, left:left + fit_width]
    painted[:] = sampled[..., :3]
    painted[~inner[top:top + fit_height, left:left + fit_width]] = 0
    return output


def render_frame(state, width=1280, height=720, calibration=None, preview=True,
                 calibration_mode=False, now=None, marker_box=DEFAULT_MARKER_BOX,
                 effect='bands', content_frame=None, point_radius=8, margin_px=3,
                 content_frames=None, surface_settings=None):
    """Return opaque RGBA restricted to the selected, transformed object masks.

    ``bands`` retains the legacy animation and ignores inset settings. ``points``
    draws stationary white/cyan disks entirely inside an inset boundary. ``media``
    contain-fits an RGB/RGBA frame as documented by ``_media_image``. New effects
    stay dark outside the inset, inside holes and outside local calibration scope.
    Version 2 scenes repeat the same content independently in each target's box;
    they never fit one image over the union. Overlap uses channel-wise maximum,
    so object ordering cannot add brightness. One global plane mapping applies.
    A target content_id selects only its entry in ``content_frames``. A missing
    entry blacks out that target; only targets without an ID use content_frame.
    ``grid`` and ``ripple`` use a canonical surface texture. ``surface_settings``
    maps target IDs to manual quads and parameters, independent of the mask.
    A supplied surface spec can also perspective-warp media; without a spec,
    legacy media placement is unchanged. Final clipping always follows warping.
    """
    state._last_render_bounds = None
    _size([width, height])
    if effect not in ('bands', 'points', 'media', 'grid', 'ripple'):
        raise ValueError('Effect must be bands, points, media, grid or ripple.')
    if type(point_radius) is not int or not 1 <= point_radius <= 256:
        raise ValueError('Point radius must be an integer between 1 and 256 pixels.')
    if type(margin_px) is not int or not 0 <= margin_px <= 256:
        raise ValueError('Boundary margin must be an integer between 0 and 256 pixels.')
    if content_frames is not None and not isinstance(content_frames, dict):
        raise ValueError('content_frames must be a dictionary of content IDs to RGB/RGBA frames.')
    if surface_settings is not None and (not isinstance(surface_settings, dict)
            or any(type(key) is not int or key < 0 for key in surface_settings)):
        raise ValueError('surface_settings must map integer target IDs to surface specifications.')
    if calibration_mode:
        state.render_status = 'calibration_pattern'
        return calibration_pattern(width, height, marker_box=marker_box)
    image = np.zeros((height, width, 4), np.uint8)
    image[..., 3] = 255
    packet = state.current(now)
    if packet is None:
        state.render_status = state.status_at(now)
        return image
    if packet['version'] == 2:
        moment = time.monotonic() if now is None else float(now)
        successful_status = None
        local_failures = []
        for target in packet['targets']:
            child = state._target_render_states.get(target['id'])
            if child is None:
                child = state._target_render_states[target['id']] = PacketState(state.timeout_s)
            # The whole v2 packet was validated before publication. Reuse the
            # unchanged single-target renderer and its caches for each object.
            child._packet = {key: value for key, value in packet.items() if key != 'targets'}
            child._packet.update(version=1, target=target)
            child._received_at = state._received_at
            child.last_error = ''
            part = render_frame(child, width, height, calibration, preview=preview,
                                now=moment, effect=effect, content_frame=content_frame,
                                point_radius=point_radius, margin_px=margin_px,
                                content_frames=content_frames, surface_settings=surface_settings)
            if child.render_status in ('uncalibrated_preview', 'calibrated_planar', 'local_affine_approximation'):
                successful_status = child.render_status
            elif child.render_status in ('points_no_room_black', 'missing_content_black', 'invalid_content_black',
                                         'invalid_surface_black', 'surface_disabled_black'):
                local_failures.append((target['id'], child.render_status, child.last_error))
            else:
                # A missing/mismatched global mapping or invalid shared media
                # must not leave an earlier object partially lit in this frame.
                image[..., :3] = 0
                state.render_status, state.last_error = child.render_status, child.last_error
                return image
            if child._last_render_bounds is not None:
                left, top, right, bottom = child._last_render_bounds
                region = image[top:bottom, left:right, :3]
                np.maximum(region, part[top:bottom, left:right, :3], out=region)
        state.render_status = successful_status or (local_failures[0][1] if local_failures else 'no_target')
        state.last_error = '; '.join(f'Object {object_id}: {reason or status}'
                                    for object_id, status, reason in local_failures if status != 'points_no_room_black')
        return image
    support = None
    if preview:
        homography = np.eye(3)
        state.render_status = 'uncalibrated_preview'
    else:
        if calibration is None:
            state.render_status = 'uncalibrated_black'
            return image
        try:
            checked = validate_calibration(calibration,
                [packet['source']['width'], packet['source']['height']], [width, height])
            homography = np.asarray(checked['homography_camera_to_projector'], dtype=float)
            if checked['method'] == 'manual_four_point_local_affine':
                support = checked['support_polygon_uv']
                state.render_status = 'local_affine_approximation'
            else:
                state.render_status = 'calibrated_planar'
        except (ValueError, TypeError, OverflowError, np.linalg.LinAlgError) as exc:
            state.last_error = str(exc)
            state.render_status = 'calibration_mismatch_black'
            return image
    target_id = packet['target']['id']
    explicit_surface = surface_settings is not None and target_id in surface_settings
    surface = None
    if explicit_surface:
        from projection_surface import validate_surface_settings
        try:
            surface = validate_surface_settings(surface_settings[target_id])
        except (ValueError, TypeError, OverflowError) as exc:
            state.last_error = str(exc)
            state.render_status = 'invalid_surface_black'
            return image
    plane = surface.get('plane') if surface is not None and not preview else None
    rings = packet['target']['contours']
    key = (width, height, packet['source']['width'], packet['source']['height'],
           homography.tobytes(), json.dumps(rings, separators=(',', ':')),
           json.dumps(support, separators=(',', ':')), json.dumps(plane, sort_keys=True))
    try:
        if state._render_cache is None or state._render_cache[0] != key:
            mask = (_plane_target_mask(packet, packet['target'], width, height, plane)
                    if plane is not None else
                    _mapped_target_mask(packet['target'], width, height, homography, support))
            state._render_cache = (key, mask)
        mask = state._render_cache[1]
    except (ValueError, OverflowError, FloatingPointError) as exc:
        state.last_error = str(exc)
        state.render_status = 'invalid_surface_black' if plane is not None else 'invalid_geometry_black'
        return image
    if state._bounds_cache is None or state._bounds_cache[0] != key:
        ys, xs = np.nonzero(mask)
        bounds = ((int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)
                  if len(xs) else (0, 0, 0, 0))
        state._bounds_cache = (key, bounds)
    left, top, right, bottom = state._last_render_bounds = state._bounds_cache[1]
    # Everything outside this object box is already black. Computing effects
    # and copying pixels only inside the box keeps multi-object frames from
    # repeatedly scanning and overwriting an entire projector-sized image.
    local_mask = mask[top:bottom, left:right]
    if explicit_surface or effect in ('grid', 'ripple'):
        if not local_mask.any():
            return image
        from projection_surface import default_surface_settings, validate_surface_settings, render_surface
        moment = time.monotonic() if now is None else float(now)
        try:
            if explicit_surface:
                surface = validate_surface_settings(surface_settings[target_id])
            else:
                surface_key = (key, packet['session_id'], target_id)
                if state._surface_cache is None or state._surface_cache[0] != surface_key:
                    state._surface_cache = (surface_key, default_surface_settings(mask, now=moment))
                surface = dict(state._surface_cache[1], mode=effect)
            if not surface['enabled']:
                state.render_status = 'surface_disabled_black'
                return image
            content_id = packet['target'].get('content_id')
            selected_frame = (content_frames or {}).get(content_id) if content_id else content_frame
            if surface['mode'] == 'media' and selected_frame is None:
                state.render_status = 'missing_content_black'
                state.last_error = f'No frame provided for content {content_id or "default"}.'
                return image
            inset_key = (key, 'surface_inset', margin_px)
            if state._effect_cache is None or state._effect_cache[0] != inset_key:
                state._effect_cache = (inset_key, _inset_mask(local_mask, margin_px))
            image[top:bottom, left:right, :3] = render_surface(
                surface, state._effect_cache[1], output_size=(width, height), origin=(left, top),
                now=moment, content_frame=selected_frame)
        except (ValueError, TypeError, OverflowError, FloatingPointError) as exc:
            state.last_error = str(exc)
            state.render_status = 'invalid_surface_black'
        return image
    if effect != 'bands':
        effect_key = (key, effect, point_radius, margin_px)
        if state._effect_cache is None or state._effect_cache[0] != effect_key:
            payload = (_points_image(local_mask, point_radius, margin_px) if effect == 'points'
                       else _inset_mask(local_mask, margin_px))
            state._effect_cache = (effect_key, payload)
        if effect == 'points':
            image[top:bottom, left:right, :3] = state._effect_cache[1]
            if not state._effect_cache[1].any():
                state.render_status = 'points_no_room_black'
        else:
            content_id = packet['target'].get('content_id')
            selected_frame = (content_frames or {}).get(content_id) if content_id else content_frame
            if selected_frame is None:
                state.render_status = 'missing_content_black'
                if content_id:
                    state.last_error = f'No frame provided for content {content_id}.'
            else:
                try:
                    image[top:bottom, left:right, :3] = _media_image(selected_frame, local_mask, state._effect_cache[1])
                except (ValueError, TypeError, OverflowError) as exc:
                    state.last_error = str(exc)
                    state.render_status = 'invalid_content_black'
        return image
    moment = time.monotonic() if now is None else float(now)
    pulse = .6 + .15 * math.sin(moment * 2 * math.pi / 3)
    ys, xs = np.nonzero(local_mask)
    if len(ys):
        span = max(1, int(ys.max() - ys.min()))
        progress = (moment / 4) % 1.0
        band = np.abs((ys - ys.min()) / span - progress) < .065
        intensity = np.where(band, 1., pulse)
        image[top + ys, left + xs, :3] = np.rint(intensity[:, None] * [40, 210, 255]).astype(np.uint8)
    return image

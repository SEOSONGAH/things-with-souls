"""Four-point planar calibration from Gemini 2 RGB to a projector image.

Project the four calibration markers onto one flat surface,
freeze the camera image, then click their centers in red/green/blue/yellow order.
This estimates a 2D homography; it is not a 3D projector calibration.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

import cv2
import numpy as np

from rgb_camera import RGBFrame, RGBSource
from projection_render import DEFAULT_MARKER_BOX, MARKER_POINTS, marker_points_from_box
from korean_ui import KoreanCanvas


ROOT = Path(__file__).resolve().parent
WINDOW = 'Gemini 2 | Projector Four-Point Calibration'
PROJECTOR_POINTS_UV = np.array(MARKER_POINTS, np.float64)
MARKER_COLORS = ((40, 40, 255), (40, 240, 40), (255, 90, 30), (40, 235, 255))
MARKER_NAMES = ('RED', 'GREEN', 'BLUE', 'YELLOW')
MARKER_NAMES_KO = ('빨강', '초록', '파랑', '노랑')


def _friendly_error(error):
    """Keep geometry exceptions intact while explaining corrective actions in the UI."""
    message = str(error)
    if 'already exists' in message:
        return '기존 보정 파일이 있습니다. 제어창으로 돌아가 새 보정을 선택하세요.'
    if 'Freeze the camera' in message:
        return '먼저 화면을 고정한 다음 네 마커를 선택하세요.'
    if 'exactly four' in message:
        return '빨강·초록·파랑·노랑 마커의 중심을 하나씩, 총 네 번 클릭하세요.'
    if 'too close' in message or 'too little' in message or '64 camera pixels' in message:
        return '마커 사이가 너무 좁습니다. 마커 간격을 넓히거나 카메라를 더 가까이 놓고 다시 보정하세요.'
    if 'quadrilateral' in message or 'crossing' in message or 'convex' in message:
        return '마커 순서를 확인하세요. 빨강 → 초록 → 파랑 → 노랑 순서로 다시 선택하세요.'
    if 'residual exceeds' in message:
        return '점들이 잘 맞지 않습니다. 각 마커 중심을 다시 찍거나 더 평평한 면을 사용하세요.'
    if 'horizon' in message or 'ill-conditioned' in message or 'stable homography' in message or 'singular' in message:
        return '현재 점으로 위치를 맞추기 어렵습니다. 같은 면의 네 마커를 확인하고 점을 다시 선택하세요.'
    if 'inside the camera image' in message:
        return '네 마커가 모두 카메라 화면 안에 보여야 합니다.'
    return '보정에 실패했습니다. 점과 파일 저장 위치를 확인하세요. ' + message


def _size_pair(value, label):
    if (not isinstance(value, (tuple, list)) or len(value) != 2
            or any(type(item) is not int or not 2 <= item <= 8192 for item in value)):
        raise ValueError(f'{label} must be integer [width, height], each 2-8192.')
    return np.array(value, np.float64)


def _transform(points, matrix):
    homogeneous = np.column_stack((points, np.ones(len(points)))) @ matrix.T
    if np.any(np.abs(homogeneous[:, 2]) < 1e-9):
        raise ValueError('Calibration crosses a projective horizon.')
    return homogeneous[:, :2] / homogeneous[:, 2, None]


def fit_calibration(points_px, camera_size, projector_size, projector_points_uv=None, *, local_affine=False):
    """Fit four named corresponding points, retaining explicit normalized units.

    Points are the camera locations of the known projected marker centers, in
    red/green/blue/yellow order. The low reprojection residual merely describes
    a four-point fit and is not evidence of projection accuracy on other planes.
    """
    camera = _size_pair(camera_size, 'Camera size')
    projector = _size_pair(projector_size, 'Projector size')
    try:
        destination = np.asarray(PROJECTOR_POINTS_UV if projector_points_uv is None else projector_points_uv,
                                 np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError('Projector marker positions must be four normalized coordinate pairs.') from exc
    if (destination.shape != (4, 2) or not np.isfinite(destination).all()
            or np.any(destination < 0) or np.any(destination > 1)):
        raise ValueError('Projector marker positions must be four finite pairs within 0..1.')
    destination_edges = np.roll(destination, -1, axis=0) - destination
    destination_turns = (destination_edges[:, 0] * np.roll(destination_edges[:, 1], -1)
                         - destination_edges[:, 1] * np.roll(destination_edges[:, 0], -1))
    if not (np.all(destination_turns > 1e-6) or np.all(destination_turns < -1e-6)):
        raise ValueError('Projector marker positions must form a convex quadrilateral in color order.')
    try:
        pixels = np.asarray(points_px, np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError('Click exactly four finite camera pixel pairs.') from exc
    if pixels.shape != (4, 2) or not np.isfinite(pixels).all():
        raise ValueError('Click exactly four finite camera pixel pairs.')
    if np.any(pixels < 0) or np.any(pixels > camera - 1):
        raise ValueError('All marker centers must be inside the camera image.')
    edges_px = np.roll(pixels, -1, axis=0) - pixels
    if np.min(np.linalg.norm(edges_px, axis=1)) < 8:
        raise ValueError('Marker centers are too close. Use a larger, clearly visible plane.')
    source = pixels / (camera - 1)
    edges = np.roll(source, -1, axis=0) - source
    cross = edges[:, 0] * np.roll(edges[:, 1], -1) - edges[:, 1] * np.roll(edges[:, 0], -1)
    if not (np.all(cross > 1e-5) or np.all(cross < -1e-5)):
        raise ValueError('The four points must form a convex quadrilateral in marker order, without crossing.')
    area = abs(np.sum(source[:, 0] * np.roll(source[:, 1], -1)
                      - source[:, 1] * np.roll(source[:, 0], -1))) / 2
    if local_affine and area * np.prod(camera - 1) < 64:
        raise ValueError('Local calibration needs at least 64 camera pixels of visible marker area.')
    if not local_affine and area < .001:
        raise ValueError('Calibration covers too little of the camera image. Spread the visible markers.')
    rows, rhs = [], []
    for (x, y), (u, v) in zip(source, destination):
        rows.extend(([x, y, 1, 0, 0, 0, -u*x, -u*y],
                     [0, 0, 0, x, y, 1, -v*x, -v*y]))
        rhs.extend((u, v))
    system = (np.column_stack((source, np.ones(4))) if local_affine
              else np.asarray(rows, np.float64))
    condition = float(np.linalg.cond(system))
    if not np.isfinite(condition) or condition > 1e7:
        raise ValueError('Calibration is ill-conditioned. Use a less oblique view and spread the markers.')
    try:
        if local_affine:
            affine, _, rank, _ = np.linalg.lstsq(system, destination, rcond=None)
            if rank != 3:
                raise ValueError('Local marker points do not define an affine mapping.')
            matrix = np.vstack((affine.T, [0., 0., 1.]))
        else:
            matrix = np.r_[np.linalg.solve(system, rhs), 1.].reshape(3, 3)
    except np.linalg.LinAlgError as exc:
        raise ValueError('Calibration points do not define a stable homography.') from exc
    if not np.isfinite(matrix).all() or abs(np.linalg.det(matrix)) < 1e-10:
        raise ValueError('Calibration matrix is singular.')
    image_corners = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]])
    denominators = np.column_stack((image_corners, np.ones(4))) @ matrix[2]
    if not (np.all(denominators > 1e-6) or np.all(denominators < -1e-6)):
        raise ValueError('Calibration crosses a horizon inside the camera image. Use a less oblique view.')
    projected = _transform(source, matrix)
    errors_px = np.linalg.norm((projected - destination) * (projector - 1), axis=1)
    if local_affine and errors_px.max() > 5:
        raise ValueError('Local affine fit residual exceeds 5 projector pixels. Recheck marker centers or use a flatter patch.')
    result = {
        'schema': 'gemini_projector_calibration', 'version': 1,
        'camera_size': [int(v) for v in camera], 'projector_size': [int(v) for v in projector],
        'homography_camera_to_projector': matrix.tolist(), 'coords_top_left': True,
        'source_points_uv': source.tolist(), 'projector_points_uv': destination.tolist(),
        'method': ('manual_four_point_local_affine' if local_affine else 'manual_four_point_planar'),
        'created_at': datetime.now(timezone.utc).isoformat(),
        'quality': {'linear_system_condition': condition, 'source_area_fraction': float(area),
                    'fit_max_error_projector_px': float(errors_px.max()),
                    'accuracy_verified': False},
        'limitations': 'Manual four-point fit on one fixed plane only. Fit residual is not physical accuracy. '
                       'Curved objects, surfaces at another height, lens distortion, moved cameras/projectors '
                       'and changed projector scaling/keystone require further calibration.',
    }
    if local_affine:
        result.update(scope='local_approximation', support_polygon_uv=source.tolist())
        result['limitations'] = ('Local affine approximation only inside the four clicked marker centers. '
                                 'A curved surface is approximated as a small front patch; the rest of the object is uncalibrated. '
                                 'Fit residual is not measured physical accuracy. Moving any device or object requires recalibration.')
    return result


def _write_json_atomic(path, data, *, overwrite=False):
    """Commit a complete UTF-8 record; preserve any previous record on failure."""
    path = Path(path)
    encoded = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    temporary, reserved = None, False
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', newline='\n',
                                         dir=path.parent, prefix='.calibration-', suffix='.tmp', delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        if not overwrite:
            with path.open('x', encoding='utf-8'):
                pass
            reserved = True
        os.replace(temporary, path)
        temporary, reserved = None, False
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        if reserved:
            path.unlink(missing_ok=True)


def _write_png(path, image):
    success, encoded = cv2.imencode('.png', image)
    if not success:
        raise OSError(f'Could not encode {path.name}.')
    # Each saved pair has a new UUID. Never replace an older calibration image.
    with Path(path).open('xb') as handle:
        handle.write(encoded.tobytes())


class CalibrationUI:
    def __init__(self, args):
        self.args = args
        self.frame = None
        self.static = self.frozen = False
        self.points = []
        self.display_scale = 1.0
        self.view_origin = (0, 0)
        self.view_width = self.view_height = 0
        self.message = '왼쪽에서 실제로 비친 네 색 마커를 찾은 뒤 오른쪽의 [화면 고정]을 누르세요.'
        self.source_message = ''
        self.buttons = {}
        self.pending_key = None
        self.return_after_save = False

    def update_frame(self, frame):
        if self.frozen:
            return
        color = np.asarray(frame.color_bgr)
        if color.dtype != np.uint8 or color.ndim != 3 or color.shape[2] != 3:
            raise ValueError('Calibration requires a uint8 BGR camera image.')
        self.frame = RGBFrame(color.copy(), deepcopy(frame.metadata))

    def mouse(self, event, x, y, flags, param):
        if event != cv2.EVENT_LBUTTONDOWN or self.frame is None:
            return
        for name, (rect, key, enabled) in self.buttons.items():
            left, top, right, bottom = rect
            if left <= x < right and top <= y < bottom:
                if enabled:
                    self.pending_key = key
                    if name == 'save':
                        self.return_after_save = True
                return
        if not self.frozen:
            self.message = '먼저 오른쪽 [화면 고정]을 누르세요. 고정한 영상에서 마커 중심을 선택합니다.'
            return
        if not 0 <= x < self.view_width or not 0 <= y < self.view_height:
            return
        if len(self.points) == 4:
            self.message = '네 점을 선택했습니다. 순서를 확인하고 [저장 후 돌아가기]를 누르세요.'
            return
        h, w = self.frame.color_bgr.shape[:2]
        point = (min(w - 1, self.view_origin[0] + int(x / self.display_scale)),
                 min(h - 1, self.view_origin[1] + int(y / self.display_scale)))
        self.points.append(point)
        if len(self.points) < 4:
            self.message = f'다음은 {len(self.points)+1}번 {MARKER_NAMES_KO[len(self.points)]} 마커입니다. 왼쪽 영상에서 실제 점의 중심을 클릭하세요.'
        else:
            try:
                self.fit()
                self.message = '네 점 계산이 완료됐습니다. 실제 마커의 중심과 색 순서를 확인한 뒤 저장하세요.'
            except ValueError as exc:
                self.message = _friendly_error(exc)

    def fit(self):
        if self.frame is None:
            raise ValueError('No camera image available.')
        h, w = self.frame.color_bgr.shape[:2]
        box = getattr(self.args, 'marker_box', DEFAULT_MARKER_BOX)
        data = fit_calibration(self.points, [w, h], [self.args.projector_width, self.args.projector_height],
                               projector_points_uv=marker_points_from_box(box),
                               local_affine=getattr(self.args, 'local_affine', False))
        data['marker_box_uv'] = list(box)
        return data

    def handle_key(self, key):
        if key == 32:
            if self.static:
                self.message = '저장된 영상은 이미 고정돼 있습니다. [점 전체 지우기]로 다시 선택할 수 있습니다.'
                return
            self.frozen = not self.frozen
            if self.frozen:
                self.message = '화면을 고정했습니다. 왼쪽 영상의 빨강 → 초록 → 파랑 → 노랑 마커 중심을 순서대로 클릭하세요.'
            else:
                self.points = []
                self.frame = None
                self.message = '실시간 영상을 다시 보고 있습니다. 이전 점은 지워졌습니다. 배치를 확인하고 다시 고정하세요.'
                return 'resumed'
        elif key in (8, 127):
            if self.points:
                self.points.pop()
            self.message = f'다음은 {len(self.points)+1}번 {MARKER_NAMES_KO[len(self.points)]} 마커 중심입니다.'
        elif key in (ord('r'), ord('R')):
            self.points = []
            self.message = '선택한 점을 지웠습니다. 고정된 영상에서 빨강 마커부터 다시 선택하세요.'
        elif key in (ord('s'), ord('S')):
            return self.save()

    def render(self):
        if self.frame is None:
            raise ValueError('No image to render.')
        h, w = self.frame.color_bgr.shape[:2]
        crop = getattr(self.args, 'view_crop', None)
        x0, y0, crop_w, crop_h = crop if crop is not None else (0, 0, w, h)
        if x0 < 0 or y0 < 0 or crop_w < 2 or crop_h < 2 or x0 + crop_w > w or y0 + crop_h > h:
            raise ValueError('View crop must stay within the full camera image.')
        self.view_origin = (x0, y0)
        self.display_scale = self.args.view_width / crop_w if crop is not None else min(1., self.args.view_width / w)
        self.view_width, self.view_height = round(crop_w * self.display_scale), round(crop_h * self.display_scale)
        view = self.frame.color_bgr.copy()
        for index, point in enumerate(self.points):
            cv2.drawMarker(view, point, MARKER_COLORS[index], cv2.MARKER_CROSS, 19, 2)
            cv2.circle(view, point, 9, MARKER_COLORS[index], 1)
            cv2.putText(view, str(index + 1), (point[0] + 10, point[1] - 10),
                        cv2.FONT_HERSHEY_SIMPLEX, .65, MARKER_COLORS[index], 2, cv2.LINE_AA)
        if len(self.points) == 4:
            cv2.polylines(view, [np.array(self.points, np.int32)], True, (230, 230, 230), 1)
        canvas = np.full((max(700, self.view_height + 150), self.view_width + 470, 3), (24, 26, 31), np.uint8)
        canvas[:self.view_height, :self.view_width] = cv2.resize(view[y0:y0+crop_h, x0:x0+crop_w],
                                                             (self.view_width, self.view_height))
        ui = KoreanCanvas(canvas)
        px, panel_width = self.view_width + 18, 434
        local_affine = getattr(self.args, 'local_affine', False)
        ready = False
        if self.frozen and len(self.points) == 4:
            try:
                self.fit()
                ready = True
            except ValueError:
                pass
        ui.text(px, 18, '투사 위치 맞추기', size=23, color=(90, 215, 255))
        ui.text(px, 52, f'카메라 {w}×{h}  ·  빔 {self.args.projector_width}×{self.args.projector_height}', size=15)
        if not self.frozen:
            step = '1. 네 마커가 보이면 화면을 고정하세요'
            guidance = '왼쪽 영상에서 실제로 비친 네 색 점을 찾으세요.\n모두 보이면 아래 [화면 고정]을 누르세요.'
        elif len(self.points) < 4:
            step = f'2. {MARKER_NAMES_KO[len(self.points)]} 마커 중심을 클릭하세요'
            guidance = '사물 모서리가 아니라 색 점 중심을 클릭합니다.\n빨강 → 초록 → 파랑 → 노랑 순서입니다.'
        elif ready:
            step = '3. 선택한 기준점을 저장하세요'
            guidance = '선택한 점이 실제 마커 중심인지 확인하세요.\n저장 후 3단계에서 실물의 투사 위치를 확인합니다.'
        else:
            step = '점을 다시 확인하세요'
            guidance = '선택한 점의 위치나 순서가 맞지 않습니다.\n[한 점 취소] 또는 [점 전체 지우기]로 수정하세요.'
        ui.text(px, 87, step, size=19, color=(125, 235, 170), max_width=panel_width)
        ui.text(px, 122, guidance, size=16, max_width=panel_width)
        for index, name in enumerate(MARKER_NAMES_KO):
            selected = f'선택됨 {self.points[index]}' if index < len(self.points) else '선택 대기'
            ui.text(px, 184 + index * 30, f'{index+1}. {name}  ·  {selected}', size=18,
                    color=tuple(reversed(MARKER_COLORS[index])), max_width=panel_width)
        half = (panel_width - 12) // 2
        self.buttons = {
            'freeze': ((px, 326, px + half, 370), 32, not self.static),
            'undo': ((px + half + 12, 326, px + panel_width, 370), 8, bool(self.points)),
            'reset': ((px, 382, px + half, 426), ord('r'), bool(self.points)),
            'save': ((px + half + 12, 382, px + panel_width, 426), ord('s'), ready),
            'cancel': ((px, 438, px + panel_width, 482), ord('q'), True),
        }
        labels = {'freeze': '다시 보기 (Space)' if self.frozen else '화면 고정 (Space)',
                  'undo': '한 점 취소', 'reset': '점 전체 지우기',
                  'save': '저장 후 돌아가기', 'cancel': '저장하지 않고 돌아가기'}
        for name, (rect, _key, enabled) in self.buttons.items():
            ui.button(rect, labels[name], enabled=enabled,
                      accent=(name == 'save' and ready) or (name == 'freeze' and not self.frozen))
        ui.text(px, 501, '투사할 표면과 같은 면에서 보정하세요', size=18, color=(255, 214, 120))
        ui.text(px, 532, '네 점은 모두 같은 평면에 비쳐야 합니다.\n벽에서 맞춘 좌표를 앞쪽 사물에 그대로 쓸 수 없습니다.\n카메라·빔·사물을 움직이면 다시 보정하세요.',
                size=15, max_width=panel_width)
        note = ('작은 앞면 근사: 네 점 사이의 좁은 영역에만 투사합니다.\n텀블러의 굽은 면 전체가 맞는다는 뜻은 아닙니다.' if local_affine else
                '텀블러는 좁은 앞면에서 먼저 확인하세요.\n곡면 전체 정합은 이 평면 보정으로 보장되지 않습니다.')
        ui.text(px, 612, note, size=15, max_width=panel_width)
        ui.text(px, 669, '키보드: Space 고정 · Backspace 취소 · S 저장 · Q 종료',
                size=13, max_width=panel_width)
        yy = ui.text(12, self.view_height + 12, self.message, size=16,
                     max_width=max(280, self.view_width - 24))
        if self.source_message:
            ui.text(12, yy + 6, self.source_message, size=16, color=(255, 190, 110),
                    max_width=max(280, self.view_width - 24))
        return ui.finish()

    def save(self):
        if not self.frozen:
            raise ValueError('Freeze the camera before saving a calibration.')
        data = self.fit()
        path = self.args.output
        if path.exists() and not self.args.overwrite:
            raise FileExistsError('Calibration file already exists. Use --overwrite or a new --output path.')
        path.parent.mkdir(parents=True, exist_ok=True)
        suffix = uuid.uuid4().hex[:12]
        raw = path.with_name(f'{path.stem}_{suffix}_camera.png')
        review = path.with_name(f'{path.stem}_{suffix}_review.png')
        data.update(camera=deepcopy(self.frame.metadata), camera_image=raw.name, review_image=review.name)
        # Validate JSON before writing either artifact; captures use unique names.
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        _write_png(raw, self.frame.color_bgr)
        _write_png(review, self.render())
        _write_json_atomic(path, data, overwrite=self.args.overwrite)
        self.message = f'보정을 저장했습니다: {path.name}. 이제 제어창에서 사물 투사를 시작하세요.'
        print(f'Saved planar projector calibration: {path.resolve()}', flush=True)
        return path


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group()
    inputs.add_argument('--image', type=Path)
    inputs.add_argument('--replay', type=Path, help='Read the RGB image from a saved RGB-D snapshot')
    parser.add_argument('--output', type=Path, default=ROOT / 'projector_calibration.json')
    parser.add_argument('--overwrite', action='store_true', help='Atomically replace an existing calibration JSON')
    parser.add_argument('--exit-on-save', action='store_true', help='Close after successfully saving the calibration')
    parser.add_argument('--stop-file', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--projector-width', type=int, default=1280)
    parser.add_argument('--projector-height', type=int, default=720)
    parser.add_argument('--marker-box', type=float, nargs=4, default=list(DEFAULT_MARKER_BOX),
                        metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'),
                        help='Normalized projector marker box; must match the projected pattern')
    parser.add_argument('--device-index', type=int, default=0)
    parser.add_argument('--width', type=int, default=640)
    parser.add_argument('--fps', type=int, default=30)
    parser.add_argument('--view-width', type=int, default=960)
    parser.add_argument('--view-crop', type=int, nargs=4, metavar=('X', 'Y', 'WIDTH', 'HEIGHT'),
                        help='Magnify a camera-pixel rectangle for clicking; saved coordinates remain full-image pixels')
    parser.add_argument('--local-affine', action='store_true',
                        help='Approximate only the small front patch within four marker centers using an affine fit')
    args = parser.parse_args(argv)
    if not 160 <= args.width <= 1920 or not 1 <= args.fps <= 30 or args.device_index < 0 or args.view_width < 320:
        parser.error('Invalid camera or display settings.')
    if not 32 <= args.projector_width <= 8192 or not 32 <= args.projector_height <= 8192:
        parser.error('Projector dimensions must each be 32-8192.')
    if args.view_crop is not None and (min(args.view_crop[:2]) < 0 or min(args.view_crop[2:]) < 2):
        parser.error('View crop requires nonnegative X/Y and WIDTH/HEIGHT of at least 2 pixels.')
    try:
        marker_points_from_box(args.marker_box)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def main(argv=None):
    args = parse_args(argv)
    from projection_display import enable_dpi_awareness
    enable_dpi_awareness()
    ui, source, window_created = CalibrationUI(args), None, False
    try:
        if args.replay:
            from rgbd_io import load_rgbd
            frame = load_rgbd(args.replay)
            ui.update_frame(RGBFrame(frame.color_bgr, frame.metadata))
            ui.static = ui.frozen = True
            ui.message = '저장된 영상을 열었습니다. 실제로 비친 빨강 → 초록 → 파랑 → 노랑 마커 중심을 클릭하세요.'
        elif args.image:
            color = cv2.imdecode(np.fromfile(args.image, np.uint8), cv2.IMREAD_COLOR)
            if color is None:
                raise ValueError(f'Could not read image: {args.image}')
            ui.update_frame(RGBFrame(color, {'source': 'saved_calibration_image', 'path': str(args.image)}))
            ui.static = ui.frozen = True
            ui.message = '저장된 영상을 열었습니다. 실제로 비친 빨강 → 초록 → 파랑 → 노랑 마커 중심을 클릭하세요.'
        else:
            source = RGBSource(device_index=args.device_index, width=args.width, fps=args.fps).start()
            print('Gemini 2 RGB only. Close the aiming app while calibrating so only one app owns the camera.', flush=True)
        last_frame_at = time.monotonic()
        while True:
            if args.stop_file is not None and args.stop_file.exists():
                break
            if source is not None and not ui.frozen:
                frame = source.read(timeout_ms=100)
                if frame is not None:
                    ui.update_frame(frame)
                    last_frame_at = time.monotonic()
                    ui.source_message = ''
                elif not source.warming_up and time.monotonic() - last_frame_at > 2:
                    ui.source_message = '카메라의 새 영상이 들어오지 않습니다. 연결을 확인하고 실시간 영상이 돌아온 뒤 보정하세요.'
                if time.monotonic() - last_frame_at > 12:
                    raise RuntimeError('No color frames for 12 seconds. Check USB and close other camera apps.')
            if ui.frame is None:
                continue
            if not window_created:
                cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
                cv2.setMouseCallback(WINDOW, ui.mouse)
                window_created = True
            cv2.imshow(WINDOW, ui.render())
            key = cv2.waitKey(20) & 0xFF
            pending = getattr(ui, 'pending_key', None)
            if isinstance(pending, int):
                ui.pending_key = None
                if key not in (27, ord('q'), ord('Q')):
                    key = pending
            if key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
            try:
                result = ui.handle_key(key)
                if result == 'resumed':
                    last_frame_at = time.monotonic()
                elif (args.exit_on_save or getattr(ui, 'return_after_save', False) is True) and isinstance(result, Path):
                    break
            except (ValueError, RuntimeError, OSError, cv2.error) as exc:
                ui.message = _friendly_error(exc)
                print(f'Calibration action failed: {exc}', file=sys.stderr)
        return 0
    except (ValueError, RuntimeError, OSError, ImportError, cv2.error) as exc:
        print(f'Projector calibration error: {exc}', file=sys.stderr)
        return 1
    finally:
        if source is not None:
            source.close()
        if window_created:
            cv2.destroyAllWindows()


if __name__ == '__main__':
    raise SystemExit(main())

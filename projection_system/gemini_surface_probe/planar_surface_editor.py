"""Explicit, reversible camera/projector four-point alignment for flat faces.

The owner renders ``preview_settings`` for the selected object only. ``settings``
is an owned draft: commit it only when ``applied`` is true after the window closes.
This module never opens a camera, projector window, or nested Tk event loop.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import math
import os
from pathlib import Path
import time

import cv2
import numpy as np

from projection_render import packet_targets
from projection_surface import validate_surface_settings
from projection_surface_editor import target_fingerprint


CORNER_NAMES = ('1 왼쪽 위', '2 오른쪽 위', '3 오른쪽 아래', '4 왼쪽 아래')
MARKER_UV = ((.12, .12), (.88, .12), (.88, .88), (.12, .88))
MARKER_COLORS = ('#ff5050', '#50ff50', '#508cff', '#ffe650')
UNIT_QUAD = ((0., 0.), (1., 0.), (1., 1.), (0., 1.))


def editor_geometry(work_area):
    """Fit client content to the current monitor, reserving borders/taskbar space."""
    left, top, right, bottom = map(int, work_area)
    available_width, available_height = max(1, right - left), max(1, bottom - top)
    width = min(1240, max(1, available_width - 32))
    height = min(840, max(1, available_height - 64))
    x = left + (available_width - width) // 2
    y = top + min(16, max(0, (available_height - height - 32) // 2))
    return width, height, x, y, min(760, width), min(500, height)


def monitor_work_area(parent):
    """Read this window's monitor work area in the process' existing DPI mode."""
    if os.name == 'nt':
        try:
            import ctypes
            from ctypes import wintypes
            class MonitorInfo(ctypes.Structure):
                _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                            ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]
            user32 = ctypes.WinDLL('user32', use_last_error=True)
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = wintypes.HMONITOR
            user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
            user32.GetMonitorInfoW.restype = wintypes.BOOL
            monitor = user32.MonitorFromWindow(parent.winfo_id(), 2)
            info = MonitorInfo(); info.cbSize = ctypes.sizeof(info)
            if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                rect = info.rcWork
                return rect.left, rect.top, rect.right, rect.bottom
        except (OSError, AttributeError, TypeError):
            pass
    return (0, 0, int(parent.winfo_screenwidth()), int(parent.winfo_screenheight()))


def checked_quad(value):
    """Normalized TL/TR/BR/BL coordinates; reject crossed or collapsed faces."""
    if not isinstance(value, (list, tuple, np.ndarray)) or np.asarray(value).shape != (4, 2):
        raise ValueError('앞면의 네 모서리를 왼쪽 위부터 시계 방향으로 지정하세요.')
    points = np.asarray(value, np.float64)
    if not np.isfinite(points).all() or np.any(points < 0) or np.any(points > 1):
        raise ValueError('네 점은 화면 안에 있어야 합니다.')
    edges = np.roll(points, -1, axis=0) - points
    turns = edges[:, 0] * np.roll(edges[:, 1], -1) - edges[:, 1] * np.roll(edges[:, 0], -1)
    if not np.all(turns > 1e-7):
        raise ValueError('모서리가 교차하거나 너무 좁습니다. 왼쪽 위 → 오른쪽 위 → 오른쪽 아래 → 왼쪽 아래 순서로 지정하세요.')
    return points.tolist()


def map_points(points, source_quad, destination_quad):
    source = np.asarray(checked_quad(source_quad), np.float32)
    destination = np.asarray(checked_quad(destination_quad), np.float32)
    matrix = cv2.getPerspectiveTransform(source, destination)
    result = cv2.perspectiveTransform(np.asarray(points, np.float64).reshape(1, -1, 2), matrix)[0]
    if not np.isfinite(result).all():
        raise ValueError('네 점 대응을 계산할 수 없습니다.')
    return result.tolist()


def camera_target_mask(packet, target):
    """Unwarped camera silhouette; subtract holes after combining all exteriors."""
    width, height = int(packet['source']['width']), int(packet['source']['height'])
    if min(width, height) < 2 or max(width, height) > 8192:
        raise ValueError('카메라 영상 크기가 올바르지 않습니다.')
    mask = np.zeros((height, width), np.uint8)
    contours = target['contours']
    for holes in (False, True):
        for contour in contours:
            if bool(contour.get('hole', False)) != holes:
                continue
            points = np.rint(np.asarray(contour['points'], np.float64) * [width - 1, height - 1]).astype(np.int32)
            cv2.fillPoly(mask, [points], 0 if holes else 1)
    return mask.astype(bool)


def point_inside(mask, point):
    values = np.asarray(point, np.float64)
    if values.shape != (2,) or not np.isfinite(values).all() or np.any(values < 0) or np.any(values > 1):
        return False
    height, width = mask.shape
    x, y = np.rint(values * [width - 1, height - 1]).astype(int)
    return bool(mask[y, x])


def initial_projector_quad(camera_quad, calibration):
    points = np.asarray(checked_quad(camera_quad), np.float64)
    matrix = np.asarray(calibration['homography_camera_to_projector'], np.float64)
    homogeneous = np.column_stack((points, np.ones(4))) @ matrix.T
    if not np.isfinite(homogeneous).all() or np.any(np.abs(homogeneous[:, 2]) < 1e-9):
        raise ValueError('현재 위치 보정으로 이 면을 계산할 수 없습니다.')
    projected = homogeneous[:, :2] / homogeneous[:, 2, None]
    try:
        return checked_quad(projected)
    except ValueError as exc:
        raise ValueError('예상 투사 위치가 빔 화면 밖이거나 뒤집혀 있습니다. 2단계 위치 보정을 먼저 확인하세요.') from exc


def moved_quad(quad, width, height, dx_pixels=0., dy_pixels=0., corner=None, scale=1.):
    points = np.asarray(checked_quad(quad), np.float64)
    if min(width, height) < 2 or not all(math.isfinite(float(v)) for v in (dx_pixels, dy_pixels, scale)) or scale <= 0:
        raise ValueError('이동·크기 값을 확인하세요.')
    if corner is None:
        center = points.mean(axis=0)
        points = center + (points - center) * float(scale)
        points += [dx_pixels / (width - 1), dy_pixels / (height - 1)]
    else:
        if type(corner) is not int or not 0 <= corner < 4:
            raise ValueError('조절할 모서리를 선택하세요.')
        points[corner] += [dx_pixels / (width - 1), dy_pixels / (height - 1)]
    return checked_quad(points)


def fixed_crop(mask, padding=.2, minimum_pixels=48):
    """Stable target crop in camera pixels, independent of every subsequent edit."""
    ys, xs = np.nonzero(mask)
    if not len(xs):
        raise ValueError('선택한 사물의 외곽선이 없습니다.')
    height, width = mask.shape
    cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    span_x = min(width, max(minimum_pixels, (xs.max() - xs.min() + 1) * (1 + padding * 2)))
    span_y = min(height, max(minimum_pixels, (ys.max() - ys.min() + 1) * (1 + padding * 2)))
    left, top = max(0., min(width - span_x, cx - span_x / 2)), max(0., min(height - span_y, cy - span_y / 2))
    return (int(math.floor(left)), int(math.floor(top)), int(math.ceil(left + span_x)), int(math.ceil(top + span_y)))


def projector_crop(quad, width, height):
    """Choose a stable enlarged editing view once, rather than following a drag."""
    points = np.asarray(checked_quad(quad)) * [width - 1, height - 1]
    left, top = points.min(axis=0); right, bottom = points.max(axis=0)
    span_x, span_y = min(width, max(120., (right - left) * 1.7)), min(height, max(100., (bottom - top) * 1.7))
    left = max(0., min(width - span_x, (left + right - span_x) / 2))
    top = max(0., min(height - span_y, (top + bottom - span_y) / 2))
    return (int(math.floor(left)), int(math.floor(top)), int(math.ceil(left + span_x)), int(math.ceil(top + span_y)))


@dataclass(frozen=True)
class Viewport:
    """Fit a fixed source crop to a canvas without stretching the live image."""
    crop: tuple
    source_size: tuple
    canvas_size: tuple

    @property
    def scale(self):
        left, top, right, bottom = self.crop
        return min(self.canvas_size[0] / (right - left), self.canvas_size[1] / (bottom - top))

    @property
    def offset(self):
        left, top, right, bottom = self.crop
        return ((self.canvas_size[0] - (right - left) * self.scale) / 2,
                (self.canvas_size[1] - (bottom - top) * self.scale) / 2)

    def to_canvas(self, uv):
        left, top, _, _ = self.crop
        x, y = np.asarray(uv) * [self.source_size[0] - 1, self.source_size[1] - 1]
        ox, oy = self.offset
        return (ox + (x - left) * self.scale, oy + (y - top) * self.scale)

    def to_uv(self, x, y):
        ox, oy = self.offset
        left, top, right, bottom = self.crop
        px, py = (x - ox) / self.scale + left, (y - oy) / self.scale + top
        if not (left <= px < right and top <= py < bottom):
            return None
        return (float(px / (self.source_size[0] - 1)), float(py / (self.source_size[1] - 1)))


class PlanarSurfaceModel:
    """Headless draft with per-target undo and session-bound geometry identity."""
    def __init__(self, width, height, calibration, packet, settings=None):
        self.width, self.height = int(width), int(height)
        self.calibration = deepcopy(calibration)
        self.packet = deepcopy(packet)
        self.session_id = packet.get('session_id') if packet else None
        self.camera_size = [int(packet['source']['width']), int(packet['source']['height'])] if packet else [0, 0]
        self.targets = {item['id']: deepcopy(item) for item in packet_targets(packet)}
        self.fingerprints = {key: target_fingerprint(packet, target) for key, target in self.targets.items()}
        self.masks = {key: camera_target_mask(packet, target) for key, target in self.targets.items()}
        self.crops = {key: fixed_crop(mask) for key, mask in self.masks.items()}
        self.original_settings = deepcopy(settings or {})
        self.settings = {key: deepcopy(value) for key, value in (settings or {}).items() if key in self.targets}
        self.selected_id = next(iter(sorted(self.targets)), None)
        self.points = {}
        self.history = {key: [] for key in self.targets}
        self.changed_ids = set()
        self.invalidated = False
        for key in self.targets:
            plane = self.settings.get(key, {}).get('plane')
            if plane and plane.get('camera_size') == self.camera_size and plane.get('projector_size') == [width, height]:
                points = checked_quad(plane['camera_quad_uv'])
                self.points[key] = deepcopy(points) if all(point_inside(self.masks[key], point) for point in points) else []
            else:
                self.points[key] = []
        self.original_points = deepcopy(self.points)

    def check_packet(self, packet):
        current = {item['id']: target_fingerprint(packet, item) for item in packet_targets(packet)} if packet else {}
        if (not packet or packet.get('session_id') != self.session_id or current != self.fingerprints
                or not (packet['source'].get('held') or packet['source'].get('static'))):
            self.invalidated = True
        return not self.invalidated

    def remember(self):
        key = self.selected_id
        self.history[key].append((deepcopy(self.settings.get(key)), deepcopy(self.points[key]), key in self.changed_ids))
        del self.history[key][:-40]

    def select(self, object_id):
        if object_id not in self.targets:
            raise ValueError('현재 선택된 사물을 확인하세요.')
        self.selected_id = object_id

    def begin_points(self):
        self.remember()
        self.points[self.selected_id] = []

    def add_point(self, point):
        key = self.selected_id
        if self.invalidated or key is None:
            raise ValueError('사물 선택이 바뀌었습니다. 창을 닫고 다시 여세요.')
        if not point_inside(self.masks[key], point):
            raise ValueError('사물 외곽선 안쪽의 앞면을 클릭하세요. 빈 구멍과 배경은 선택할 수 없습니다.')
        points = self.points[key]
        if len(points) >= 4:
            raise ValueError('다시 지정하려면 「앞면 네 점 다시 지정」을 누르세요.')
        candidate = [*deepcopy(points), [float(point[0]), float(point[1])]]
        if len(candidate) == 4:
            checked_quad(candidate)
            projected = initial_projector_quad(candidate, self.calibration)
        self.remember()
        self.points[key] = candidate
        if len(candidate) == 4:
            base = deepcopy(self.settings.get(key, {}))
            base.pop('plane', None)
            base.update(quad_uv=deepcopy(projected), mode='grid', enabled=True)
            # Keep new plane data independent of a validator under active migration.
            base = validate_surface_settings(base)
            base['plane'] = {'camera_quad_uv': deepcopy(candidate), 'projector_quad_uv': deepcopy(projected),
                             'camera_size': self.camera_size[:], 'projector_size': [self.width, self.height]}
            self.settings[key] = base
            self.changed_ids.add(key)
        return len(candidate)

    def complete(self):
        key = self.selected_id
        return key is not None and len(self.points[key]) == 4 and 'plane' in self.settings.get(key, {})

    def set_projector_quad(self, quad, *, remember=True):
        if not self.complete() or self.invalidated:
            raise ValueError('먼저 카메라 화면에서 앞면 네 점을 지정하세요.')
        quad = checked_quad(quad)
        if remember:
            self.remember()
        spec = self.settings[self.selected_id]
        spec['plane']['projector_quad_uv'] = deepcopy(quad)
        spec['quad_uv'] = deepcopy(quad)
        self.changed_ids.add(self.selected_id)

    def nudge(self, dx_pixels, dy_pixels, corner=None, scale=1.):
        if not self.complete():
            raise ValueError('앞면 네 점을 먼저 지정하세요.')
        self.set_projector_quad(moved_quad(self.settings[self.selected_id]['plane']['projector_quad_uv'],
                                          self.width, self.height, dx_pixels, dy_pixels, corner, scale))

    def set_aspect(self, width, height):
        width, height = float(width), float(height)
        if not math.isfinite(width) or not math.isfinite(height) or width <= 0 or height <= 0 or not .2 <= width / height <= 5:
            raise ValueError('실제 앞면의 가로·세로를 입력하세요. 가로÷세로는 0.2~5 범위입니다.')
        if not self.complete():
            raise ValueError('앞면 네 점을 먼저 지정하세요.')
        self.remember()
        self.settings[self.selected_id]['aspect'] = width / height
        self.changed_ids.add(self.selected_id)

    def set_dimensions(self, width_cm, height_cm):
        """Optional user measurements, never an inferred physical measurement."""
        width_text, height_text = str(width_cm).strip(), str(height_cm).strip()
        if not width_text and not height_text:
            return False
        if not width_text or not height_text:
            raise ValueError('가로와 세로를 모두 입력하거나, 두 칸을 모두 비워 기존 비율을 유지하세요.')
        self.set_aspect(width_text, height_text)
        return True

    def undo(self):
        key = self.selected_id
        if not self.history[key]:
            return False
        settings, points, changed = self.history[key].pop()
        if settings is None:
            self.settings.pop(key, None)
        else:
            self.settings[key] = settings
        self.points[key] = points
        if changed:
            self.changed_ids.add(key)
        else:
            self.changed_ids.discard(key)
        return True

    def reset(self):
        key = self.selected_id
        self.remember()
        original = self.original_settings.get(key)
        if original is None:
            self.settings.pop(key, None)
        else:
            self.settings[key] = deepcopy(original)
        self.points[key] = deepcopy(self.original_points[key])
        self.changed_ids.discard(key)

    def marker_points(self, camera=False):
        if not self.complete():
            return []
        plane = self.settings[self.selected_id]['plane']
        return map_points(MARKER_UV, UNIT_QUAD, plane['camera_quad_uv' if camera else 'projector_quad_uv'])


class PlanarSurfaceEditor:
    def __init__(self, width, height, calibration, parent=None, packet=None,
                 observation_dir=None, initial_settings=None):
        import tkinter as tk
        from tkinter import ttk
        from PIL import Image, ImageTk
        if parent is None:
            raise ValueError('평면 보정창은 통합 작업실에서 열어 주세요.')
        self.tk, self.ttk, self.Image, self.ImageTk = tk, ttk, Image, ImageTk
        self.model = PlanarSurfaceModel(width, height, calibration, packet, initial_settings)
        self.settings = self.model.settings
        self.width, self.height = int(width), int(height)
        self.observation_dir = Path(observation_dir) if observation_dir is not None else None
        self.closed, self.applied = False, False
        self.observation_ready = False
        self.mode = 'markers'
        self._manual_pause = False
        self._last_read = -math.inf
        self._image = None
        self._photo = None
        self._camera_view = self._projector_view = None
        self._projector_crops = {}
        self._dragging = False
        self._selected_corner = 0
        self.root = tk.Toplevel(parent)
        self.root.transient(parent)
        self.root.title('사물 앞면 네 점 보정 · 실시간 카메라로 맞추기')
        window_width, window_height, x, y, minimum_width, minimum_height = editor_geometry(monitor_work_area(parent))
        self.root.geometry(f'{window_width}x{window_height}{x:+d}{y:+d}')
        self.root.minsize(minimum_width, minimum_height)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self._build()
        self._load_selection()
        self.update(packet, now=time.monotonic())

    @property
    def selected_id(self):
        return self.model.selected_id

    @property
    def changed_ids(self):
        return set(self.model.changed_ids)

    @property
    def paused(self):
        return self._manual_pause or not self.observation_ready or self.model.invalidated or not self.model.complete()

    @paused.setter
    def paused(self, value):
        self._manual_pause = bool(value)

    @property
    def preview_settings(self):
        if self.closed or self.paused:
            return {}
        spec = deepcopy(self.settings[self.selected_id])
        spec['mode'] = self.mode
        return {self.selected_id: spec}

    @property
    def marker_points_uv(self):
        return self.model.marker_points()

    def _build(self):
        tk, ttk = self.tk, self.ttk
        frame = ttk.Frame(self.root, padding=10); frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(4, weight=1)
        heading = ttk.Label(frame, text='앞면 네 점을 고른 뒤, 카메라 속 빔 점을 같은 색 링에 맞추세요.',
                            font=('맑은 고딕', 14, 'bold'), wraplength=900)
        heading.grid(row=0, column=0, sticky='ew')
        ttk.Label(frame, text='① 앞면 지정  →  ② 빔 네 점 조절  →  ③ 원·격자·영상 확인  →  적용',
                  foreground='#35465b').grid(row=1, column=0, sticky='w', pady=(4, 6))
        bar = ttk.Frame(frame); bar.grid(row=2, column=0, sticky='ew')
        ttk.Label(bar, text='조절할 사물').pack(side='left')
        self.choices = {f"사물 #{key} · {value.get('label', '')}": key for key, value in self.model.targets.items()}
        self.target_var = tk.StringVar()
        self.target_combo = ttk.Combobox(bar, textvariable=self.target_var, values=list(self.choices), state='readonly', width=32)
        self.target_combo.pack(side='left', padx=8)
        self.target_combo.bind('<<ComboboxSelected>>', self._select_target)
        ttk.Label(bar, text='이 창에서는 선택한 사물 하나만 투사합니다.').pack(side='left')
        self.camera_status = tk.StringVar(value='실시간 카메라를 기다리는 중 · 투사 일시정지')
        camera_label = ttk.Label(frame, textvariable=self.camera_status, foreground='#42566b', wraplength=900)
        camera_label.grid(row=3, column=0, sticky='ew', pady=5)
        body = ttk.Frame(frame); body.grid(row=4, column=0, sticky='nsew')
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=3, minsize=260)
        body.columnconfigure(1, weight=2, minsize=340)
        left = ttk.LabelFrame(body, text='① 실제 카메라 · 사물 앞면을 확대해서 보기', padding=8)
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        left.columnconfigure(0, weight=1); left.rowconfigure(0, weight=1)
        self.camera_canvas = tk.Canvas(left, width=420, height=220, background='#111820', highlightthickness=0)
        self.camera_canvas.grid(row=0, column=0, sticky='nsew')
        self.camera_canvas.bind('<Button-1>', self._camera_click)
        self.camera_canvas.bind('<Configure>', lambda event: self._draw_camera())
        self.point_status = tk.StringVar()
        point_label = ttk.Label(left, textvariable=self.point_status, wraplength=420)
        point_label.grid(row=1, column=0, sticky='ew', pady=5)
        ttk.Button(left, text='앞면 네 점 다시 지정', command=self._restart_points).grid(row=2, column=0, sticky='w')
        camera_help = ttk.Label(left, text='초록 외곽선 안쪽을 클릭하세요. 작은 색 링은 목표 위치입니다. 실제 빔 점은 카메라 영상에 보입니다.',
                                wraplength=420)
        camera_help.grid(row=3, column=0, sticky='ew', pady=5)
        left.bind('<Configure>', lambda event: [label.configure(wraplength=max(180, event.width - 24))
                                               for label in (point_label, camera_help)])
        controls = ttk.Frame(body); controls.grid(row=0, column=1, sticky='nsew')
        controls.columnconfigure(0, weight=1); controls.rowconfigure(1, weight=1)
        ttk.Label(controls, text='오른쪽 조절 항목은 스크롤해서 확인하세요.', foreground='#42566b').grid(row=0, column=0, columnspan=2, sticky='w', pady=(0, 4))
        self.controls_canvas = tk.Canvas(controls, width=380, height=1, highlightthickness=0)
        self.controls_canvas.grid(row=1, column=0, sticky='nsew')
        self.controls_scrollbar = ttk.Scrollbar(controls, orient='vertical', command=self.controls_canvas.yview)
        self.controls_scrollbar.grid(row=1, column=1, sticky='ns')
        self.controls_canvas.configure(yscrollcommand=self.controls_scrollbar.set)
        right = self.controls_frame = ttk.Frame(self.controls_canvas, padding=(0, 0, 8, 12))
        self._controls_window = self.controls_canvas.create_window(0, 0, window=right, anchor='nw')
        right.bind('<Configure>', lambda event: self.controls_canvas.configure(scrollregion=self.controls_canvas.bbox('all')))
        self.controls_canvas.bind('<Configure>', lambda event: self.controls_canvas.itemconfigure(self._controls_window, width=event.width))
        ttk.Label(right, text='② 빔 네 점 조절', font=('맑은 고딕', 12, 'bold')).pack(anchor='w')
        self.projector_canvas = tk.Canvas(right, width=370, height=180, background='#18212c', highlightthickness=0)
        self.projector_canvas.pack(fill='x', pady=6)
        self.projector_canvas.bind('<Button-1>', self._drag_start)
        self.projector_canvas.bind('<B1-Motion>', self._drag_move)
        self.projector_canvas.bind('<ButtonRelease-1>', lambda event: setattr(self, '_dragging', False))
        self.projector_canvas.bind('<Configure>', lambda event: self._draw_projector())
        view_bar = ttk.Frame(right); view_bar.pack(fill='x')
        ttk.Label(view_bar, text='빔 좌표 확대 · 점 드래그 / 화살표').pack(side='left')
        ttk.Button(view_bar, text='보기 맞춤', command=self._refit_projector).pack(side='right')
        self.corner_var = tk.IntVar(value=0)
        corners = ttk.Frame(right); corners.pack(fill='x', pady=6)
        for index, title in enumerate(CORNER_NAMES):
            ttk.Radiobutton(corners, text=title, variable=self.corner_var, value=index,
                            command=self._corner_changed).grid(row=index // 2, column=index % 2, sticky='w', padx=3)
        options = ttk.Frame(right); options.pack(fill='x')
        self.move_all_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(options, text='전체 이동', variable=self.move_all_var).pack(side='left')
        self.step_var = tk.IntVar(value=1)
        for step in (1, 10):
            ttk.Radiobutton(options, text=f'{step}px', variable=self.step_var, value=step).pack(side='left', padx=3)
        arrows = ttk.Frame(right); arrows.pack(pady=6)
        for label, dx, dy, column, row in (('↑', 0, -1, 1, 0), ('←', -1, 0, 0, 1), ('→', 1, 0, 2, 1), ('↓', 0, 1, 1, 2)):
            ttk.Button(arrows, text=label, width=5, command=lambda x=dx, y=dy: self._nudge(x, y)).grid(row=row, column=column, padx=2, pady=1)
        scale_row = ttk.Frame(right); scale_row.pack(fill='x')
        ttk.Button(scale_row, text='전체 2% 작게', command=lambda: self._scale(.98)).pack(side='left')
        ttk.Button(scale_row, text='전체 2% 크게', command=lambda: self._scale(1.02)).pack(side='left', padx=5)
        history = ttk.Frame(right); history.pack(fill='x', pady=6)
        ttk.Button(history, text='한 단계 되돌리기', command=self._undo).pack(side='left')
        ttk.Button(history, text='이 사물 처음 상태', command=self._reset).pack(side='left', padx=5)
        aspect = ttk.LabelFrame(right, text='선택 입력 · 앞면 실제 치수', padding=6); aspect.pack(fill='x', pady=4)
        dimensions = ttk.Frame(aspect); dimensions.pack(fill='x')
        self.aspect_width, self.aspect_height = tk.StringVar(value=''), tk.StringVar(value='')
        ttk.Label(dimensions, text='가로').pack(side='left')
        ttk.Entry(dimensions, textvariable=self.aspect_width, width=5).pack(side='left', padx=3)
        ttk.Label(dimensions, text='cm  세로').pack(side='left')
        ttk.Entry(dimensions, textvariable=self.aspect_height, width=5).pack(side='left', padx=3)
        ttk.Label(dimensions, text='cm').pack(side='left')
        ttk.Button(dimensions, text='비율 계산', command=self._aspect).pack(side='left', padx=4)
        ttk.Label(aspect, text='직접 잰 길이로 원·눈 모양의 비율을 맞춥니다.\n자동 측정은 아니며, 빈칸이면 기존 비율을 유지합니다.', wraplength=355).pack(anchor='w', pady=3)
        advanced = ttk.Frame(aspect); advanced.pack(fill='x')
        ttk.Label(advanced, text='고급 · 가로÷세로').pack(side='left')
        self.aspect_var = tk.StringVar(value='1')
        ttk.Entry(advanced, textvariable=self.aspect_var, width=7).pack(side='left', padx=5)
        ttk.Button(advanced, text='직접 적용', command=self._aspect_advanced).pack(side='left')
        tests = ttk.LabelFrame(right, text='③ 테스트할 출력', padding=6); tests.pack(fill='x', pady=4)
        self.mode_var = tk.StringVar(value='markers')
        for mode, title in (('markers', '네 색 점'), ('grid', '원·격자'), ('media', '영상')):
            ttk.Radiobutton(tests, text=title, variable=self.mode_var, value=mode, command=self._mode_changed).pack(side='left')
        self.message = tk.StringVar(value='카메라가 연결되면 사물 앞면의 왼쪽 위부터 클릭하세요.')
        message_label = ttk.Label(frame, textvariable=self.message, wraplength=900, foreground='#204e77')
        message_label.grid(row=5, column=0, sticky='ew', pady=(7, 5))
        frame.bind('<Configure>', lambda event: [label.configure(wraplength=max(300, event.width - 24))
                                                for label in (heading, camera_label, message_label)])
        # The footer has a separate unweighted grid row: tall scroll content can
        # never push Apply/Cancel below the visible window.
        footer = self.footer = ttk.Frame(frame); footer.grid(row=6, column=0, sticky='ew')
        footer.columnconfigure(0, weight=1)
        actions = ttk.Frame(footer); actions.grid(row=0, column=1, sticky='e')
        self.apply_button = ttk.Button(actions, text='보정 적용하고 닫기', command=self.apply)
        self.apply_button.pack(side='right', ipadx=12, ipady=5)
        self.cancel_button = ttk.Button(actions, text='취소 · 기존 보정 유지', command=self.close)
        self.cancel_button.pack(side='right', padx=8)
        self.pause_button = ttk.Button(footer, text='투사 잠시 끄기', command=self._toggle_pause)
        self.pause_button.grid(row=0, column=0, sticky='w')
        ttk.Label(footer, text='방향키: 선택 점 이동 · Shift + 방향키: 10px').grid(row=1, column=0, columnspan=2, sticky='w', pady=(3, 0))
        for key, delta in (('Left', (-1, 0)), ('Right', (1, 0)), ('Up', (0, -1)), ('Down', (0, 1))):
            self.root.bind('<' + key + '>', lambda event, d=delta: self._key_nudge(event, *d))
        self.root.bind('<Escape>', lambda event: self.close())
        self.root.bind('<MouseWheel>', self._scroll_controls, add='+')
        self.root.bind('<Button-4>', self._scroll_controls, add='+')
        self.root.bind('<Button-5>', self._scroll_controls, add='+')

    def _scroll_controls(self, event):
        widget = event.widget
        while widget is not None and widget not in (self.controls_frame, self.controls_canvas):
            widget = getattr(widget, 'master', None)
        if widget is None:
            return None
        delta = getattr(event, 'delta', 0)
        number = getattr(event, 'num', None)
        units = (-max(1, abs(int(delta)) // 120) if delta > 0 else max(1, abs(int(delta)) // 120)) if delta else (-1 if number == 4 else 1)
        self.controls_canvas.yview_scroll(units * 3, 'units')
        return 'break'

    def _editable(self):
        if not self.observation_ready:
            raise ValueError('최신 카메라 영상을 기다리고 있습니다. 연결이 돌아오면 조절하세요.')
        if self.model.invalidated:
            raise ValueError('카메라의 사물 선택이 바뀌었습니다. 취소 후 현재 사물로 다시 여세요.')

    def _load_selection(self):
        key = self.selected_id
        if key is None:
            self.point_status.set('선택된 사물이 없습니다. 취소 후 카메라에서 사물을 선택하세요.')
            return
        self.target_var.set(next(title for title, value in self.choices.items() if value == key))
        self.aspect_width.set(''); self.aspect_height.set('')
        self.aspect_var.set(f"{self.settings.get(key, {}).get('aspect', 1.):.4g}")
        self._selected_corner = 0; self.corner_var.set(0)
        self._dragging = False
        self._refresh_points()
        self._draw_camera(); self._draw_projector()

    def _select_target(self, event=None):
        self.model.select(self.choices[self.target_var.get()])
        self._load_selection()

    def _refresh_points(self):
        count = len(self.model.points.get(self.selected_id, []))
        self.point_status.set(f'앞면 {count}/4점 지정 · 다음: {CORNER_NAMES[count]}' if count < 4 else
                              '앞면 네 점 완료. 오른쪽 조절로 카메라 속 실제 빔 점을 같은 색 링에 맞추세요.')
        self.apply_button.configure(state='normal' if self.observation_ready and self.model.complete() and not self.model.invalidated else 'disabled')

    def _perform(self, function, success='조절했습니다. 카메라 속 실제 빔 위치를 확인하세요.'):
        try:
            self._editable(); function()
            self.message.set(success)
        except (ValueError, TypeError) as exc:
            self.message.set(str(exc))
        self._refresh_points(); self._draw_camera(); self._draw_projector()

    def _camera_click(self, event):
        if self._camera_view is None:
            return
        point = self._camera_view.to_uv(event.x, event.y)
        if point is None:
            return
        if len(self.model.points.get(self.selected_id, [])) == 4:
            coords = [self._camera_view.to_canvas(uv) for uv in self.model.points[self.selected_id]]
            self._selected_corner = int(np.argmin([math.hypot(x - event.x, y - event.y) for x, y in coords]))
            self.corner_var.set(self._selected_corner); self._draw_camera(); self._draw_projector()
            return
        self._perform(lambda: self.model.add_point(point), '앞면 점을 지정했습니다. 네 점을 모두 고르면 빔 조절을 시작합니다.')

    def _restart_points(self):
        self._perform(self.model.begin_points, '왼쪽 위 → 오른쪽 위 → 오른쪽 아래 → 왼쪽 아래 순서로 다시 클릭하세요.')
        self._projector_crops.pop(self.selected_id, None)

    def _corner_changed(self):
        self._selected_corner = self.corner_var.get()
        self._draw_camera(); self._draw_projector()

    def _nudge(self, dx, dy, step=None):
        amount = self.step_var.get() if step is None else step
        corner = None if self.move_all_var.get() else self._selected_corner
        self._perform(lambda: self.model.nudge(dx * amount, dy * amount, corner))

    def _key_nudge(self, event, dx, dy):
        if event.widget.winfo_class() in ('TEntry', 'Entry', 'TCombobox', 'TSpinbox'):
            return None
        self._nudge(dx, dy, 10 if event.state & 0x1 else 1)
        return 'break'

    def _scale(self, scale):
        self._perform(lambda: self.model.nudge(0, 0, None, scale))

    def _undo(self):
        self._perform(self.model.undo, '이 사물의 이전 조절로 되돌렸습니다.')
        self._load_selection()

    def _reset(self):
        self._perform(self.model.reset, '이 창을 열었을 때의 사물 보정으로 되돌렸습니다.')
        self._load_selection()

    def _aspect(self):
        def calculate():
            changed = self.model.set_dimensions(self.aspect_width.get(), self.aspect_height.get())
            if self.model.complete():
                self.aspect_var.set(f"{self.settings[self.selected_id]['aspect']:.4g}")
            return changed
        self._perform(calculate, '입력된 치수의 비율을 적용했습니다. 빈칸이면 기존 비율을 유지합니다. 원·격자로 확인하세요.')

    def _aspect_advanced(self):
        self._perform(lambda: self.model.set_aspect(self.aspect_var.get(), 1), '앞면 가로÷세로 비율을 직접 적용했습니다.')

    def _refit_projector(self):
        self._projector_crops.pop(self.selected_id, None)
        self._draw_projector()

    def _mode_changed(self):
        self.mode = self.mode_var.get()
        self.message.set('영상은 연결된 사물의 콘텐츠를 사용합니다. 미등록 사물은 임시 테스트 화면을 표시합니다.' if self.mode == 'media' else
                         '네 색 점으로 위치를 맞추고 원·격자로 형태를 확인하세요.')

    def _toggle_pause(self):
        self._manual_pause = not self._manual_pause
        self.pause_button.configure(text='테스트 투사 켜기' if self._manual_pause else '투사 잠시 끄기')

    def _drag_start(self, event):
        if self._projector_view is None or not self.model.complete():
            return
        try:
            self._editable()
            quad = self.settings[self.selected_id]['plane']['projector_quad_uv']
            distances = [math.hypot(x - event.x, y - event.y) for x, y in [self._projector_view.to_canvas(uv) for uv in quad]]
            if min(distances) > 24:
                return
            self._selected_corner = int(np.argmin(distances)); self.corner_var.set(self._selected_corner)
            self.model.remember(); self._dragging = True
            self._draw_projector()
        except ValueError as exc:
            self.message.set(str(exc))

    def _drag_move(self, event):
        if not self._dragging or self._projector_view is None:
            return
        point = self._projector_view.to_uv(event.x, event.y)
        if point is None:
            return
        def change():
            quad = deepcopy(self.settings[self.selected_id]['plane']['projector_quad_uv'])
            quad[self._selected_corner] = list(point)
            self.model.set_projector_quad(quad, remember=False)
        self._perform(change)

    def _draw_camera(self):
        canvas = self.camera_canvas
        canvas.delete('all')
        cw, ch = max(2, canvas.winfo_width()), max(2, canvas.winfo_height())
        if self._image is None or not self.observation_ready or self.selected_id is None:
            self._camera_view = None
            canvas.create_text(cw / 2, ch / 2, text='최신 카메라 영상 대기 중\n연결이 돌아올 때까지 빔은 검정입니다.',
                               fill='white', font=('맑은 고딕', 14), justify='center')
            return
        view = Viewport(self.model.crops[self.selected_id], tuple(self.model.camera_size), (cw, ch))
        self._camera_view = view
        left, top, right, bottom = view.crop
        crop = self.Image.fromarray(self._image[top:bottom, left:right])
        size = (max(1, round(crop.width * view.scale)), max(1, round(crop.height * view.scale)))
        crop = crop.resize(size, self.Image.Resampling.BILINEAR)
        self._photo = self.ImageTk.PhotoImage(crop, master=self.root)
        canvas.create_image(*view.offset, image=self._photo, anchor='nw')
        for contour in self.model.targets[self.selected_id]['contours']:
            points = [view.to_canvas(uv) for uv in contour['points']]
            canvas.create_line(*[v for point in points + points[:1] for v in point], fill='#44d8ad', width=1,
                               dash=(3, 3) if contour.get('hole') else ())
        points = self.model.points[self.selected_id]
        if len(points) > 1:
            line = points + points[:1] if len(points) == 4 else points
            canvas.create_line(*[v for uv in line for v in view.to_canvas(uv)], fill='#ffffff', width=2)
        for index, uv in enumerate(points):
            x, y = view.to_canvas(uv)
            canvas.create_oval(x - 6, y - 6, x + 6, y + 6, outline=MARKER_COLORS[index], width=3)
            canvas.create_text(x + 11, y - 10, text=str(index + 1), fill=MARKER_COLORS[index], font=('맑은 고딕', 12, 'bold'))
        for index, uv in enumerate(self.model.marker_points(camera=True)):
            x, y = view.to_canvas(uv)
            canvas.create_oval(x - 10, y - 10, x + 10, y + 10, outline=MARKER_COLORS[index], width=2)
            canvas.create_text(x, y - 17, text=f'목표 {index + 1}', fill=MARKER_COLORS[index], font=('맑은 고딕', 9, 'bold'))

    def _draw_projector(self):
        canvas = self.projector_canvas
        canvas.delete('all')
        cw, ch = max(2, canvas.winfo_width()), max(2, canvas.winfo_height())
        if self.model.complete() and self.selected_id not in self._projector_crops:
            self._projector_crops[self.selected_id] = projector_crop(
                self.settings[self.selected_id]['plane']['projector_quad_uv'], self.width, self.height)
        crop = self._projector_crops.get(self.selected_id, (0, 0, self.width, self.height))
        view = Viewport(crop, (self.width, self.height), (cw, ch))
        self._projector_view = view
        ox, oy = view.offset
        canvas.create_rectangle(ox, oy, ox + (crop[2] - crop[0]) * view.scale, oy + (crop[3] - crop[1]) * view.scale, outline='#718293')
        if not self.model.complete():
            canvas.create_text(cw / 2, ch / 2, text='카메라 화면에서 앞면 네 점을\n지정하면 조절점이 나타납니다.', fill='white', justify='center')
            return
        quad = self.settings[self.selected_id]['plane']['projector_quad_uv']
        points = [view.to_canvas(uv) for uv in quad]
        canvas.create_polygon(*[v for point in points for v in point], fill='#284159', outline='#a6cce9', width=2)
        for index, (x, y) in enumerate(points):
            radius = 9 if index == self._selected_corner else 6
            canvas.create_oval(x - radius, y - radius, x + radius, y + radius, fill=MARKER_COLORS[index], outline='white', width=2)
            canvas.create_text(x + 12, y - 12, text=str(index + 1), fill=MARKER_COLORS[index], font=('맑은 고딕', 12, 'bold'))

    def update(self, packet, image=None, now=None):
        if self.closed:
            return
        moment = time.monotonic() if now is None else float(now)
        if not self.model.check_packet(packet):
            self.observation_ready = False
            self._image = None
            self.camera_status.set('사물 선택 변경 · 투사 중지')
            self.message.set('사물 선택이나 카메라 세션이 바뀌었습니다. 취소 후 현재 사물로 보정창을 다시 여세요.')
        elif moment - self._last_read >= .1:
            self._last_read = moment
            try:
                from live_camera_feed import read_observation
                if self.observation_dir is None:
                    raise ValueError('실시간 카메라 경로를 기다리고 있습니다.')
                frame, metadata = read_observation(self.observation_dir)
                if metadata.get('session_id') != self.model.session_id:
                    raise ValueError('다른 카메라 세션의 영상입니다. 사물을 다시 선택하세요.')
                if [metadata.get('width'), metadata.get('height')] != self.model.camera_size:
                    raise ValueError('카메라 영상 크기가 달라졌습니다. 사물을 다시 선택하세요.')
                frame = np.asarray(frame)
                if frame.dtype != np.uint8 or frame.shape != (*self.model.camera_size[::-1], 3):
                    raise ValueError('카메라 원본 영상 형식을 확인하세요.')
                self._image = frame
                self.observation_ready = True
                self.camera_status.set(f"실시간 원본 연결됨 · 프레임 {metadata.get('sequence', '')} · 선택 사물 고정 확대")
            except (OSError, ValueError, ImportError) as exc:
                self.observation_ready = False
                self._image = None
                self.camera_status.set('실시간 카메라 대기 · 투사 일시정지 · ' + str(exc))
        self._refresh_points()
        self._draw_camera(); self._draw_projector()

    def apply(self):
        try:
            self._editable()
            if not self.model.complete():
                raise ValueError('앞면 네 점을 지정하고 실제 빔 정합을 먼저 확인하세요.')
            for key in self.model.changed_ids:
                spec = self.settings[key]
                checked_quad(spec['plane']['camera_quad_uv'])
                checked_quad(spec['plane']['projector_quad_uv'])
                spec['mode'] = 'grid'
            self.applied = True
            self.close()
        except (ValueError, KeyError) as exc:
            self.message.set(str(exc))

    def close(self):
        if self.closed:
            return
        self.closed = True
        self._manual_pause = True
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass

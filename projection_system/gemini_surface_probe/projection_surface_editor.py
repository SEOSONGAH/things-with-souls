"""Primary-screen controls for per-object texture warping and a radial pulse.

The canvas is an enlarged PROJECTOR-coordinate preview. It never sends editing
handles or diagnostic labels to the projector. The camera's observed mask stays
immutable; editing changes only the texture mapped inside that mask.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import time

import cv2
import numpy as np

from projection_render import packet_targets, projected_target_mask
from projection_surface import default_surface_settings, validate_surface_settings


PROFILE_SCHEMA = 'gemini_manual_surface_profile'
PROFILE_VERSION = 1
MAX_PROFILE_BYTES = 65536


def calibration_fingerprint(calibration, preview=False):
    value = {'preview': bool(preview), 'calibration': calibration}
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def target_fingerprint(packet, target):
    """Do not confuse a tracker number with a persistent surface identity."""
    value = {'source': [packet['source']['width'], packet['source']['height']],
             'contours': target['contours']}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode('utf-8')).hexdigest()


def surface_to_projector(settings, point):
    """Map canonical unit surface coordinates to normalized projector UV."""
    quad = np.asarray(settings['quad_uv'], dtype=np.float32)
    source = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]], np.float32)
    matrix = cv2.getPerspectiveTransform(source, quad)
    result = cv2.perspectiveTransform(np.asarray(point, np.float64).reshape(1, 1, 2), matrix)
    return result.reshape(2)


def projector_to_surface(settings, point):
    quad = np.asarray(settings['quad_uv'], dtype=np.float32)
    source = np.array([[0., 0.], [1., 0.], [1., 1.], [0., 1.]], np.float32)
    matrix = cv2.getPerspectiveTransform(quad, source)
    result = cv2.perspectiveTransform(np.asarray(point, np.float64).reshape(1, 1, 2), matrix)
    result = result.reshape(2)
    if not np.isfinite(result).all():
        raise ValueError('Invalid surface transform.')
    return result


def center_is_on_mask(settings, mask):
    """A valid quad can still move its effect center outside the real object."""
    point = surface_to_projector(settings, settings['center_uv'])
    if not np.isfinite(point).all():
        return False
    height, width = mask.shape
    x, y = np.rint(point * [width - 1, height - 1]).astype(int)
    return bool(0 <= x < width and 0 <= y < height and mask[y, x])


def make_profile(settings, width, height, calibration, *, preview=False):
    checked = validate_surface_settings(settings)
    if 'plane' in checked:
        from projection_plane import validate_plane
        checked['plane'] = validate_plane(checked['plane'],
            calibration.get('camera_size') if calibration else None, [int(width), int(height)])
    if checked['mode'] not in ('grid', 'ripple'):
        raise ValueError('This editor saves grid or ripple settings only.')
    # A monotonic time has no meaning in a different process/session.
    checked['started_at'] = 0.
    return {'schema': PROFILE_SCHEMA, 'version': PROFILE_VERSION,
            'projector_size': [int(width), int(height)],
            'calibration_fingerprint': calibration_fingerprint(calibration, preview),
            'surface': checked, 'physical_alignment_verified': False}


def read_profile(path, width, height, calibration, *, preview=False, now=None):
    path = Path(path)
    if path.stat().st_size > MAX_PROFILE_BYTES:
        raise ValueError('보정 파일이 너무 큽니다.')
    data = json.loads(path.read_text(encoding='utf-8'))
    return parse_profile(data, width, height, calibration, preview=preview, now=now)


def parse_profile(data, width, height, calibration, *, preview=False, now=None):
    """Validate a saved profile embedded in a project without a temporary file."""
    if (not isinstance(data, dict) or data.get('schema') != PROFILE_SCHEMA
            or data.get('version') != PROFILE_VERSION):
        raise ValueError('수동 왜곡 보정 파일이 아닙니다.')
    if data.get('projector_size') != [int(width), int(height)]:
        raise ValueError('저장 당시의 프로젝터 해상도와 다릅니다. 다시 보정하세요.')
    if data.get('calibration_fingerprint') != calibration_fingerprint(calibration, preview):
        raise ValueError('카메라–프로젝터 위치 보정이 변경되었습니다. 다시 보정하세요.')
    result = validate_surface_settings(data.get('surface'))
    if 'plane' in result:
        from projection_plane import validate_plane
        result['plane'] = validate_plane(result['plane'],
            calibration.get('camera_size') if calibration else None, [int(width), int(height)])
    if result['mode'] not in ('grid', 'ripple'):
        raise ValueError('이 조절창에서는 격자·확산 보정 파일만 열 수 있습니다.')
    result['started_at'] = time.monotonic() if now is None else float(now)
    result['enabled'] = True
    return validate_surface_settings(result)


class SurfaceSession:
    """Headless session model; geometry changes invalidate all associated edits."""
    def __init__(self, width, height, calibration, preview=False, initial_effect='grid'):
        if initial_effect not in ('grid', 'ripple'):
            raise ValueError('Initial surface effect must be grid or ripple.')
        self.width, self.height = int(width), int(height)
        self.calibration, self.preview = calibration, bool(preview)
        self.initial_effect = initial_effect
        self.settings = {}
        self.masks = {}
        self.fingerprints = {}
        self.session_id = None
        self.selected_id = None
        self.error = ''
        self.packet = None

    def sync(self, packet, now):
        self.error = ''
        self.packet = deepcopy(packet)
        session = packet.get('session_id') if packet is not None else None
        if session != self.session_id:
            self.settings.clear()
            self.masks.clear()
            self.fingerprints.clear()
            self.selected_id = None
            self.session_id = session
        targets = packet_targets(packet)
        ids = {target['id'] for target in targets}
        for mapping in (self.settings, self.masks, self.fingerprints):
            for object_id in tuple(mapping):
                if object_id not in ids:
                    del mapping[object_id]
        for target in targets:
            object_id = target['id']
            fingerprint = target_fingerprint(packet, target)
            if self.fingerprints.get(object_id) == fingerprint:
                continue
            # Remove old state before attempting new geometry: errors must not
            # leave a configuration attached to an old observed silhouette.
            self.settings.pop(object_id, None)
            self.masks.pop(object_id, None)
            self.fingerprints.pop(object_id, None)
            try:
                mask = projected_target_mask(packet, target, self.width, self.height,
                                             self.calibration, preview=self.preview)
                if not mask.any():
                    raise ValueError('투사 화면 안에 유효한 외곽선이 없습니다.')
                settings = default_surface_settings(mask, now=now)
                settings['mode'] = self.initial_effect
                self.settings[object_id] = validate_surface_settings(settings)
                self.masks[object_id] = mask
                self.fingerprints[object_id] = fingerprint
            except (ValueError, TypeError, KeyError, OverflowError) as exc:
                self.error = f'사물 #{object_id}: {exc}'
        if self.selected_id not in self.settings:
            self.selected_id = next(iter(sorted(self.settings)), None)

    def change(self, object_id, **values):
        if object_id not in self.settings:
            raise ValueError('먼저 카메라에서 사물을 선택하고 출력을 시작하세요.')
        candidate = {**self.settings[object_id], **values}
        checked = validate_surface_settings(candidate)
        self.settings[object_id] = checked
        return checked

    def reset(self, object_id, now):
        if object_id not in self.masks:
            return
        old = self.settings.get(object_id, {})
        self.settings[object_id] = default_surface_settings(self.masks[object_id], now=now)
        if 'plane' in old:
            self.settings[object_id].update(plane=deepcopy(old['plane']),
                quad_uv=deepcopy(old['plane']['projector_quad_uv']), aspect=old['aspect'])
        self.settings[object_id]['mode'] = 'grid'

    def refresh_mask(self, object_id):
        target = next((item for item in packet_targets(self.packet) if item['id'] == object_id), None)
        if target is not None and object_id in self.settings:
            self.masks[object_id] = projected_target_mask(self.packet, target, self.width, self.height,
                self.calibration, preview=self.preview, surface_spec=self.settings[object_id])


class SurfaceEditor:
    """A nonblocking Tk window; call update once per receiver/render iteration."""
    def __init__(self, width, height, calibration, preview=False, initial_effect='grid', parent=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.model = SurfaceSession(width, height, calibration, preview, initial_effect)
        self.settings = self.model.settings
        self.width, self.height = int(width), int(height)
        self.calibration, self.preview = calibration, bool(preview)
        self.closed = False
        self.applied = False
        self.paused = False
        self._last_draw = -math.inf
        self._last_now = time.monotonic()
        self._last_selection = None
        self._last_geometry = None
        self._dragging = None
        self._drag_view = None
        self._view = None
        self._photo = None
        self._image = None
        self._center_mode = False
        self._selected_corner = 0
        self._updating = False
        self._pending_dialog = None
        self._editable = []

        self._owns_root = parent is None
        self.root = tk.Tk() if parent is None else tk.Toplevel(parent)
        if parent is not None:
            self.root.transient(parent)
        self.root.title('사물 왜곡·확산 조절')
        self.root.geometry('1080x820+30+30')
        self.root.minsize(940, 740)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.root.option_add('*Font', ('맑은 고딕', 10))
        body = ttk.Frame(self.root, padding=14)
        body.pack(fill='both', expand=True)
        ttk.Label(body, text='평평한 사물 · 수동 왜곡 보정과 중심 확산',
                  font=('맑은 고딕', 17, 'bold')).pack(anchor='w')
        ttk.Label(body, text='① 카메라 창에서 사물 선택 → 출력 시작(P)   ② 여기서 격자와 모서리 조절   ③ 중심 확산으로 확인',
                  wraplength=1010).pack(anchor='w', pady=(7, 9))

        main = ttk.Frame(body)
        main.pack(fill='both', expand=True)
        main.columnconfigure(0, weight=1)
        main.columnconfigure(1, weight=0)
        main.rowconfigure(0, weight=1)
        visual = ttk.Frame(main)
        visual.grid(row=0, column=0, sticky='nsew', padx=(0, 14))
        ttk.Label(visual, text='프로젝터 출력 좌표의 확대 미리보기 · 카메라 원본 영상이 아닙니다',
                  wraplength=700).pack(anchor='w', pady=(0, 6))
        self.canvas = tk.Canvas(visual, width=700, height=480, bg='#171c25', highlightthickness=1,
                                highlightbackground='#435267', takefocus=True)
        self.canvas.pack(fill='both', expand=True)
        self.canvas.bind('<ButtonPress-1>', self._press)
        self.canvas.bind('<B1-Motion>', self._motion)
        self.canvas.bind('<ButtonRelease-1>', self._release)
        for key in ('Left', 'Right', 'Up', 'Down'):
            self.canvas.bind('<' + key + '>', self._nudge)
            self.canvas.bind('<Shift-' + key + '>', self._nudge)
        self.canvas.bind('<Configure>', lambda _event: self._invalidate())
        ttk.Label(visual, text='1·2·3·4 = 영상의 모서리  |  주황색 + = 확산 중심\n'
                  '사물 외곽은 고정됩니다. 모서리를 움직여 영상 모양만 조절하세요.\n'
                  '선택한 모서리: 방향키 1픽셀 이동 · Shift+방향키 10픽셀',
                  wraplength=690).pack(anchor='w', pady=(7, 0))

        side = ttk.Frame(main, width=290)
        side.grid(row=0, column=1, sticky='ns')
        ttk.Label(side, text='조절할 사물').pack(anchor='w')
        self.object_var = tk.StringVar()
        self.object_combo = ttk.Combobox(side, textvariable=self.object_var, state='readonly', width=28)
        self.object_combo.pack(fill='x', pady=(3, 9))
        self.object_combo.bind('<<ComboboxSelected>>', self._select)
        self._editable.append((self.object_combo, 'readonly'))
        self.mode_var = tk.StringVar(value=initial_effect)
        modes = ttk.LabelFrame(side, text='테스트 내용', padding=8)
        modes.pack(fill='x', pady=(0, 9))
        for value, name in (('grid', '격자 + 원 · 왜곡 확인'), ('ripple', '중심에서 바깥으로 확산')):
            button = ttk.Radiobutton(modes, text=name, value=value, variable=self.mode_var,
                                     command=self._change_mode)
            button.pack(anchor='w', pady=2)
            self._editable.append((button, 'normal'))
        self.aspect_var = tk.StringVar(value='1.0')
        self.duration_var = tk.StringVar(value='2.0')
        self.brightness_var = tk.StringVar(value='0.8')
        self.softness_var = tk.StringVar(value='0.12')
        form = ttk.LabelFrame(side, text='면 비율·확산 설정', padding=8)
        form.pack(fill='x')
        for row, (text, variable, low, high, step) in enumerate((
                ('면 가로 / 세로', self.aspect_var, .2, 5., .05),
                ('확산 주기 (초)', self.duration_var, .2, 30., .1),
                ('밝기 (0~1)', self.brightness_var, 0., 1., .05),
                ('부드러움', self.softness_var, .01, .5, .01))):
            ttk.Label(form, text=text).grid(row=row, column=0, sticky='w', pady=4)
            spin = ttk.Spinbox(form, textvariable=variable, from_=low, to=high, increment=step, width=8)
            spin.grid(row=row, column=1, sticky='e', padx=(8, 0))
            spin.bind('<Return>', lambda _event: self._apply_fields())
            self._editable.append((spin, 'normal'))
        self._button(form, '위 설정 적용', self._apply_fields).grid(row=4, column=0, columnspan=2,
                                                                  sticky='ew', pady=(7, 0))
        ttk.Label(side, text='노트는 실제 면의 가로÷세로 비율을 입력하세요.\n시계 앞면의 원을 기준으로 찌그러짐을 확인하세요.',
                  wraplength=290).pack(anchor='w', pady=(7, 9))
        self.center_button = self._button(side, '확산 중심 지정 · 미리보기 클릭', self._toggle_center)
        self.center_button.pack(fill='x', pady=3)
        self._button(side, '중심 초기화', self._reset_center).pack(fill='x', pady=3)
        self._button(side, '확산 다시 시작', self._restart).pack(fill='x', pady=3)
        self._button(side, '네 모서리 초기화 · 격자로', self._reset).pack(fill='x', pady=3)
        file_row = ttk.Frame(side)
        file_row.pack(fill='x', pady=(9, 0))
        self._button(file_row, '보정 저장…', self._save).pack(side='left', expand=True, fill='x', padx=(0, 4))
        self._button(file_row, '불러오기…', self._load).pack(side='left', expand=True, fill='x')

        bottom = ttk.Frame(body)
        bottom.pack(fill='x', pady=(12, 0))
        self.pause_button = ttk.Button(bottom, text='잠시 검정으로 · 조절값 유지', command=self._toggle_pause)
        self.pause_button.pack(side='left')
        ttk.Button(bottom, text='취소 · 이전 보정 유지', command=self.close).pack(side='right')
        ttk.Button(bottom, text='적용 · 보정값 유지', command=self._apply_close).pack(side='right', padx=8)
        self.status_var = tk.StringVar(value='카메라 창에서 노트 또는 시계를 선택하고 「실제 빔 출력 시작(P)」을 누르세요.')
        ttk.Label(body, textvariable=self.status_var, wraplength=1020, foreground='#1c5982').pack(anchor='w', pady=(9, 0))
        save_help = ('재사용하려면 먼저 보정 저장을 누르세요.' if self._owns_root else
                     '조절을 마친 뒤 작업실에서 실물 정합 확인과 역할 연결을 완료하면 프로젝트에 저장됩니다.')
        ttk.Label(body, text='실물 위에서 위치와 원의 모양을 확인하세요. 이 조절은 평면 영상용이며 곡면 전체·초점·가림을 보정하지 않습니다.\n'
                  '카메라에서 재인식하거나 선택을 해제하면 조절값이 초기화됩니다. ' + save_help,
                  wraplength=1020, foreground='#73571d').pack(anchor='w', pady=(7, 0))
        self._set_enabled(False)

    def _button(self, parent, text, command):
        button = self.ttk.Button(parent, text=text, command=command)
        self._editable.append((button, 'normal'))
        return button

    def _set_enabled(self, enabled):
        for widget, state in self._editable:
            widget.configure(state=state if enabled else 'disabled')

    def _invalidate(self):
        self._last_draw = -math.inf

    def _current(self):
        return self.settings.get(self.model.selected_id)

    def _select(self, _event=None):
        value = self.object_var.get()
        try:
            object_id = int(value.split('#', 1)[1])
        except (IndexError, ValueError):
            return
        if object_id in self.settings:
            self.model.selected_id = object_id
            self._load_fields()
            self._invalidate()

    def _load_fields(self):
        spec = self._current()
        if spec is None:
            return
        self.model.refresh_mask(self.model.selected_id)
        self._updating = True
        self.mode_var.set(spec['mode'])
        for variable, key in ((self.aspect_var, 'aspect'), (self.duration_var, 'duration_s'),
                              (self.brightness_var, 'brightness'), (self.softness_var, 'softness')):
            variable.set(f'{spec[key]:.3g}')
        self.object_var.set(f'사물 #{self.model.selected_id}')
        self._updating = False

    def _change(self, **values):
        if self.closed or self._current() is None:
            return False
        try:
            self.model.change(self.model.selected_id, **values)
        except (ValueError, TypeError, OverflowError) as exc:
            self.status_var.set('적용하지 않았습니다. 모서리는 교차하지 않게 놓고 설정 범위를 확인하세요. ' + str(exc))
            return False
        self._invalidate()
        self._announce('조절값을 적용했습니다. 실제 사물 위에서 원의 모양과 중심을 확인하세요.')
        return True

    def _announce(self, message):
        spec = self._current()
        mask = self.model.masks.get(self.model.selected_id)
        if spec is not None and mask is not None and not center_is_on_mask(spec, mask):
            message = '확산 중심이 사물 밖 또는 구멍에 있습니다. 「확산 중심 지정」이나 「중심 초기화」로 옮겨 주세요.'
        self.status_var.set(message)

    def _change_mode(self):
        if self._updating:
            return
        if self._change(mode=self.mode_var.get(), started_at=self._last_now):
            self._announce('격자의 원·직선을 보며 네 모서리를 조절하세요.' if self.mode_var.get() == 'grid'
                                else '중심 확산 중입니다. 실제 사물 위에서 퍼지는 모양과 경계 안쪽 출력을 확인하세요.')

    def _apply_fields(self):
        try:
            values = dict(aspect=float(self.aspect_var.get()), duration_s=float(self.duration_var.get()),
                          brightness=float(self.brightness_var.get()), softness=float(self.softness_var.get()))
        except ValueError:
            self.status_var.set('설정은 숫자로 입력하세요. 주기 0.2~30초, 비율 0.2~5, 밝기 0~1, 부드러움 0.01~0.5입니다.')
            return
        if self._change(**values, started_at=self._last_now):
            self._load_fields()
            self._announce('설정을 적용했습니다. 모서리 보정과 외곽선은 그대로 유지됩니다.')

    def _toggle_center(self):
        self._center_mode = not self._center_mode
        self.center_button.configure(text='중심 지정 중 · 사물 안쪽 클릭' if self._center_mode else '확산 중심 지정 · 미리보기 클릭')
        self.status_var.set('원하는 중심을 사물 안쪽에서 클릭하세요. 구멍과 바깥은 선택할 수 없습니다.' if self._center_mode
                            else '번호가 붙은 모서리를 드래그해 영상의 모양을 조절하세요.')

    def _reset_center(self):
        mask = self.model.masks.get(self.model.selected_id)
        spec = self._current()
        if mask is None or spec is None:
            return
        defaults = default_surface_settings(mask, now=self._last_now)
        # Preserve a useful physical center even when the user's quad changed.
        projected = surface_to_projector(defaults, defaults['center_uv'])
        center = projector_to_surface(spec, projected)
        if np.any(center < 0) or np.any(center > 1):
            self.status_var.set('현재 영상 사각형 안에 기본 중심이 없습니다. 중심 지정으로 직접 선택하세요.')
            return
        if self._change(center_uv=center.tolist(), started_at=self._last_now):
            self.status_var.set('사물 내부의 기본 중심으로 돌아갔습니다.')

    def _restart(self):
        if self._change(started_at=self._last_now):
            self._announce('확산을 중심에서 다시 시작했습니다.')

    def _reset(self):
        self.model.reset(self.model.selected_id, self._last_now)
        self._load_fields()
        self._invalidate()
        self.status_var.set('네 모서리와 효과 설정을 초기화했습니다. 카메라–프로젝터 위치 보정은 바꾸지 않았습니다.')

    def _toggle_pause(self):
        self.paused = not self.paused
        self.pause_button.configure(text='검정 해제 · 출력 재개' if self.paused else '잠시 검정으로 · 조절값 유지')
        self.status_var.set('전체 출력을 검정으로 유지합니다. 조절값은 유지됩니다.' if self.paused
                            else '출력을 재개했습니다. 실제 사물 위의 결과를 확인하세요.')
        self._invalidate()

    def _queue_dialog(self, action):
        if self._current() is None:
            return
        if not self.paused:
            self._toggle_pause()
        # update() is called BEFORE the receiver draws its projector frame.
        # Wait until the NEXT update so that black has reached the projector
        # before a native modal file dialog can block the render/UDP loop.
        self._pending_dialog = action
        self.status_var.set('출력을 검정으로 전환한 뒤 파일 선택창을 엽니다. 닫은 뒤 직접 출력을 재개하세요.')

    def _save(self):
        self._queue_dialog(self._save_dialog)

    def _load(self):
        self._queue_dialog(self._load_dialog)

    def _save_dialog(self):
        from tkinter import filedialog
        spec = self._current()
        if spec is None:
            return
        filename = filedialog.asksaveasfilename(parent=self.root, title='선택 사물의 수동 왜곡 보정 저장',
            initialdir=str(Path(__file__).parent), initialfile='surface_profile.json', defaultextension='.json',
            filetypes=[('수동 왜곡 보정', '*.json')])
        if not filename:
            return
        try:
            data = make_profile(spec, self.width, self.height, self.calibration, preview=self.preview)
            Path(filename).write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
            self.status_var.set('선택 사물의 영상 보정을 저장했습니다. 실물 정합이 자동으로 검증된 것은 아닙니다.')
        except (ValueError, OSError) as exc:
            self.status_var.set('저장하지 못했습니다: ' + str(exc))

    def _load_dialog(self):
        from tkinter import filedialog
        if self._current() is None:
            return
        filename = filedialog.askopenfilename(parent=self.root, title='선택 사물에 적용할 수동 왜곡 보정 열기',
            initialdir=str(Path(__file__).parent), filetypes=[('수동 왜곡 보정', '*.json')])
        if not filename:
            return
        try:
            spec = read_profile(filename, self.width, self.height, self.calibration,
                                preview=self.preview, now=self._last_now)
            self.model.settings[self.model.selected_id] = spec
            if not self.paused:
                self._toggle_pause()
            self._load_fields()
            self._invalidate()
            self.status_var.set('현재 선택 사물에 불러왔습니다. 배치가 같아야 유효합니다. 모서리를 확인한 뒤 「검정 해제」를 누르세요.')
        except (ValueError, OSError, TypeError, KeyError) as exc:
            self.status_var.set('불러오지 않았습니다: ' + str(exc))

    def _screen_to_uv(self, x, y):
        view = self._drag_view if self._dragging is not None else self._view
        if view is None:
            return None
        left, top, _, _, scale, offset_x, offset_y = view
        return np.array([(left + (x - offset_x) / scale) / (self.width - 1),
                         (top + (y - offset_y) / scale) / (self.height - 1)])

    def _uv_to_screen(self, point):
        left, top, _, _, scale, offset_x, offset_y = self._view
        return np.array([(point[0] * (self.width - 1) - left) * scale + offset_x,
                         (point[1] * (self.height - 1) - top) * scale + offset_y])

    def _press(self, event):
        self.canvas.focus_set()
        spec = self._current()
        if spec is None or self._view is None:
            return
        if self._center_mode:
            point = self._screen_to_uv(event.x, event.y)
            x, y = np.rint(point * [self.width - 1, self.height - 1]).astype(int)
            if (not 0 <= x < self.width or not 0 <= y < self.height
                    or not self.model.masks[self.model.selected_id][y, x]):
                self.status_var.set('중심은 사물 외곽선 안쪽이며 구멍이 아닌 곳을 선택하세요.')
                return
            center = projector_to_surface(spec, point)
            if np.any(center < 0) or np.any(center > 1):
                self.status_var.set('현재 영상 사각형 안쪽을 선택하세요. 필요하면 네 모서리를 먼저 조절하세요.')
                return
            if self._change(center_uv=center.tolist(), started_at=self._last_now):
                self._center_mode = False
                self.center_button.configure(text='확산 중심 지정 · 미리보기 클릭')
                self.status_var.set('확산 중심을 변경했습니다.')
            return
        points = [self._uv_to_screen(point) for point in spec['quad_uv']]
        distances = [np.linalg.norm(point - [event.x, event.y]) for point in points]
        index = int(np.argmin(distances))
        if distances[index] <= 22:
            self._dragging = self._selected_corner = index
            self._drag_view = self._view
            self.status_var.set(f'{index + 1}번 모서리를 조절합니다. 방향키로도 미세 이동할 수 있습니다.')
            self._invalidate()
        else:
            self.status_var.set('번호가 붙은 모서리를 드래그하세요. 확산 중심은 오른쪽 「확산 중심 지정」을 누른 뒤 클릭하세요.')

    def _motion(self, event):
        spec = self._current()
        if self._dragging is None or spec is None:
            return
        point = np.clip(self._screen_to_uv(event.x, event.y), 0., 1.)
        quad = deepcopy(spec['quad_uv'])
        quad[self._dragging] = point.tolist()
        self._change(quad_uv=quad)

    def _release(self, _event):
        self._dragging = None
        self._drag_view = None
        self._invalidate()

    def _nudge(self, event):
        spec = self._current()
        if spec is None:
            return 'break'
        step = 10 if event.state & 0x0001 else 1
        dx, dy = {'Left': (-step, 0), 'Right': (step, 0), 'Up': (0, -step), 'Down': (0, step)}[event.keysym]
        quad = deepcopy(spec['quad_uv'])
        quad[self._selected_corner] = np.clip(np.asarray(quad[self._selected_corner])
            + [dx / (self.width - 1), dy / (self.height - 1)], 0., 1.).tolist()
        self._change(quad_uv=quad)
        return 'break'

    def _draw(self):
        from PIL import Image, ImageTk
        self.canvas.delete('all')
        cw, ch = max(100, self.canvas.winfo_width()), max(100, self.canvas.winfo_height())
        spec = self._current()
        if spec is None:
            self._view = None
            self.canvas.create_text(cw / 2, ch / 2, text='아직 출력 중인 사물이 없습니다.\n\n'
                '카메라 창에서 노트 또는 시계 클릭\n→ 「실제 빔 출력 시작(P)」\n→ 이 창에서 조절',
                fill='#d7e1ed', font=('맑은 고딕', 14), justify='center', width=cw - 40)
            return
        mask = self.model.masks[self.model.selected_id]
        ys, xs = np.nonzero(mask)
        quad = np.asarray(spec['quad_uv']) * [self.width - 1, self.height - 1]
        if self._dragging is not None and self._drag_view is not None:
            left, top, right, bottom, scale, offset_x, offset_y = self._drag_view
        else:
            left, right = min(float(xs.min()), float(quad[:, 0].min())), max(float(xs.max()), float(quad[:, 0].max()))
            top, bottom = min(float(ys.min()), float(quad[:, 1].min())), max(float(ys.max()), float(quad[:, 1].max()))
            padding = max(16, max(right - left, bottom - top) * .2)
            left, top = max(0, int(left - padding)), max(0, int(top - padding))
            right, bottom = min(self.width, int(right + padding) + 1), min(self.height, int(bottom + padding) + 1)
            scale = min((cw - 30) / max(1, right - left), (ch - 30) / max(1, bottom - top))
            offset_x = (cw - (right - left) * scale) / 2
            offset_y = (ch - (bottom - top) * scale) / 2
        self._view = (left, top, right, bottom, scale, offset_x, offset_y)
        if self._image is None:
            crop = np.zeros((bottom - top, right - left, 3), np.uint8)
        else:
            crop = np.array(self._image[top:bottom, left:right, :3], copy=True)
        local_mask = mask[top:bottom, left:right]
        crop[local_mask] = np.maximum(crop[local_mask], [24, 31, 40])
        contours, _ = cv2.findContours(local_mask.astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(crop, contours, -1, (120, 148, 170), 1)
        pil = Image.fromarray(crop).resize((max(1, round(crop.shape[1] * scale)),
                                           max(1, round(crop.shape[0] * scale))), Image.Resampling.BILINEAR)
        self._photo = ImageTk.PhotoImage(pil, master=self.root)
        self.canvas.create_image(offset_x, offset_y, anchor='nw', image=self._photo)
        screen_quad = [self._uv_to_screen(point) for point in spec['quad_uv']]
        self.canvas.create_polygon(*[coordinate for point in screen_quad for coordinate in point],
                                   outline='#78db93', fill='', width=2)
        for index, (x, y) in enumerate(screen_quad):
            color = '#ffe08a' if index == self._selected_corner else '#78db93'
            self.canvas.create_oval(x - 8, y - 8, x + 8, y + 8, fill=color, outline='#111111', width=1)
            self.canvas.create_text(x + 13, y - 13, text=str(index + 1), fill=color,
                                    font=('맑은 고딕', 14, 'bold'))
        cx, cy = self._uv_to_screen(surface_to_projector(spec, spec['center_uv']))
        self.canvas.create_line(cx - 10, cy, cx + 10, cy, fill='#ffb062', width=2)
        self.canvas.create_line(cx, cy - 10, cx, cy + 10, fill='#ffb062', width=2)
        self.canvas.create_text(12, 12, anchor='nw', text=f'사물 #{self.model.selected_id} · '
            + ('검정 유지 중' if self.paused else ('격자' if spec['mode'] == 'grid' else '중심 확산')),
            fill='#e7edf7', font=('맑은 고딕', 11, 'bold'))

    def update(self, packet, image, now):
        if self.closed:
            return
        pending_dialog, self._pending_dialog = self._pending_dialog, None
        self._last_now = float(now)
        previous_ids = tuple(sorted(self.settings))
        self.model.sync(packet, now)
        current_ids = tuple(sorted(self.settings))
        selection = self.model.selected_id
        geometry = self.model.fingerprints.get(selection)
        if current_ids != previous_ids:
            self.object_combo.configure(values=[f'사물 #{object_id}' for object_id in current_ids])
            self._set_enabled(bool(current_ids))
        if selection != self._last_selection or geometry != self._last_geometry:
            self._last_selection, self._last_geometry = selection, geometry
            self._dragging = self._drag_view = None
            self._load_fields()
            self._invalidate()
            self.status_var.set(self.model.error or ('카메라에서 사물을 선택하고 「실제 빔 출력 시작(P)」을 누르세요.'
                if selection is None else '노트·시계의 평평한 면을 보며 격자의 원·직선이 자연스럽도록 모서리를 조절하세요.'))
        if self.model.error:
            self.status_var.set(self.model.error)
        self._image = image
        try:
            if pending_dialog is not None and not self.closed and self._current() is not None:
                pending_dialog()
            if getattr(self, '_owns_root', True):
                self.root.update_idletasks()
            if now - self._last_draw >= .1:
                self._draw()
                self._last_draw = float(now)
            if getattr(self, '_owns_root', True):
                self.root.update()
        except self.tk.TclError:
            self.closed = True

    def _apply_close(self):
        try:
            for spec in self.settings.values():
                validate_surface_settings(spec)
        except (ValueError, TypeError) as exc:
            self.status_var.set(str(exc))
            return
        self.applied = True
        self.close()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.paused = True
        try:
            self.root.destroy()
        except self.tk.TclError:
            pass

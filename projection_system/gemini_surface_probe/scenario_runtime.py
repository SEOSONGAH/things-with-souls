"""Optional hardware bridge for the scenario console; offline use opens no devices.

Role names are persistent concepts, but their links to tracked object IDs are
deliberately valid only for the current, held camera scene.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
import socket
import subprocess
import sys
import tempfile
import time

import cv2
import numpy as np

from projection_display import choose_display, list_displays
from projection_preview import open_output_window
from projection_render import (MAX_PACKET_BYTES, PacketState, load_calibration,
                               packet_targets, projected_target_mask, render_frame)
from projection_surface_editor import (SurfaceEditor, read_profile, parse_profile,
                                       make_profile, target_fingerprint)
from projection_surface import default_surface_settings, validate_surface_settings

ROOT = Path(__file__).resolve().parent
ROLE_SLOTS = {'plant': 'A', 'calendar': 'B', 'clock': 'C', 'tumbler': 'D'}
RECOGNITION_MODELS = {'broad': 'yoloe-26n-seg-pf.pt', 'standard': 'yolo11n-seg.pt'}


def build_camera_command(calibration, port, stop_file, *, device_index=0, imgsz=960,
                         confidence=.20, recognition_model='broad', fps=30, margin_px=3,
                         observe_dir=None):
    """Use the same recognition options as the legacy projection workflow."""
    if type(device_index) is not int or device_index < 0:
        raise ValueError('카메라 번호를 확인하세요.')
    if type(imgsz) is not int or not 32 <= imgsz <= 1920 or imgsz % 32:
        raise ValueError('인식 크기는 32의 배수여야 합니다.')
    if type(confidence) not in (int, float) or not math.isfinite(confidence) or not .05 <= confidence <= 1:
        raise ValueError('인식 임계값은 0.05~1 범위여야 합니다.')
    if not isinstance(recognition_model, str) or recognition_model not in RECOGNITION_MODELS:
        raise ValueError('인식 모델을 확인하세요.')
    if type(fps) is not int or not 1 <= fps <= 30:
        raise ValueError('카메라 FPS는 1~30 범위여야 합니다.')
    if type(margin_px) is not int or not 0 <= margin_px <= 100:
        raise ValueError('외곽선 안쪽 여백은 0~100픽셀 범위여야 합니다.')
    command = [sys.executable, '-u', str(ROOT / 'app.py'), '--rgb-only',
            '--projection-mode', '--multi-object', '--project', '--project-region', 'object',
            '--project-port', str(port), '--width', str(calibration['camera_size'][0]),
            '--fps', str(fps), '--imgsz', str(imgsz), '--confidence', str(confidence),
            '--model', str(ROOT / 'models' / RECOGNITION_MODELS[recognition_model]),
            '--margin-px', str(margin_px), '--device-index', str(device_index),
            '--stop-file', str(stop_file), '--project-content-name',
            '보정 → 역할 연결 → 시나리오 재생 · 실제 출력은 작업실에서 시작']
    if observe_dir is not None:
        command += ['--observe-dir', str(Path(observe_dir))]
    return command


class SceneBindings:
    """Bind explicitly; expire on missing/changed geometry or a new camera session."""
    def __init__(self):
        self.bindings = {}
        self._identities = {}
        self._render_targets = {}
        self.packet = None
        self.generation = 0

    @property
    def targets(self):
        return packet_targets(self.packet)

    def sync(self, packet):
        if packet is not None and not (packet['source'].get('held') or packet['source'].get('static')):
            packet = None
        self.packet = deepcopy(packet)
        targets = {target['id']: target for target in self.targets}
        changed = False
        for role, object_id in list(self.bindings.items()):
            target = targets.get(object_id)
            identity = ((packet['session_id'], target_fingerprint(packet, target))
                        if packet is not None and target is not None else None)
            if identity != self._identities.get(role):
                self.unbind(role)
                changed = True
        if changed:
            self.generation += 1
        return changed

    def bind(self, role, target_id):
        if role not in ROLE_SLOTS:
            raise ValueError('알 수 없는 사물 역할입니다.')
        target = next((item for item in self.targets if item['id'] == target_id), None)
        if target is None or self.packet is None:
            raise ValueError('카메라에서 사물을 선택하고 P를 누른 뒤 다시 연결하세요.')
        if not (self.packet['source'].get('held') or self.packet['source'].get('static')):
            raise ValueError('사물 배치를 고정한 뒤 역할을 연결하세요.')
        if any(other != role and linked == target_id for other, linked in self.bindings.items()):
            raise ValueError('이 사물은 다른 역할에 연결되어 있습니다. 먼저 연결을 해제하세요.')
        self.bindings[role] = target_id
        self._identities[role] = (self.packet['session_id'], target_fingerprint(self.packet, target))

    def unbind(self, role):
        target_id = self.bindings.pop(role, None)
        self._render_targets.pop(target_id, None)
        self._identities.pop(role, None)

    def clear(self):
        self.bindings.clear()
        self._identities.clear()
        self._render_targets.clear()
        self.packet = None
        self.generation += 1

    def mapped_packet(self, roles):
        if self.packet is None:
            return None
        allowed = set(roles)
        packet = deepcopy(self.packet)
        by_id = {item['id']: item for item in packet_targets(packet)}
        targets = []
        for role, target_id in self.bindings.items():
            if role in allowed and target_id in by_id:
                target = by_id[target_id]
                target['content_id'] = ROLE_SLOTS[role]
                targets.append(target)
        packet.pop('target', None)
        packet.update(version=2, targets=targets)
        return packet


def render_roles(scene, frames, width, height, calibration=None, *, enabled=False,
                 profiles=None, margin_px=3, now=None):
    """Render only explicitly bound roles, using the existing final contour clip."""
    packet = scene.mapped_packet(frames) if enabled else None
    if packet is None or not packet['targets']:
        black = np.zeros((height, width, 4), np.uint8)
        black[..., 3] = 255
        return black
    moment = time.monotonic() if now is None else now
    # Multiple video frames may share the same held camera sequence. Validate
    # each mapped snapshot afresh, reusing only per-object rendering caches.
    # accept() prunes missing IDs; unbind()/clear() retire lost identities.
    state = PacketState()
    state._target_render_states = scene._render_targets
    if not state.accept(json.dumps(packet).encode('utf-8'), now=moment):
        raise ValueError(state.last_error)
    scene._render_targets = state._target_render_states
    surfaces = {}
    for role, spec in (profiles or {}).items():
        if role in scene.bindings and role in frames:
            surfaces[scene.bindings[role]] = {**spec, 'mode': 'media', 'enabled': True}
    return render_frame(state, width, height, calibration, preview=calibration is None,
                        effect='media', content_frames={ROLE_SLOTS[role]: frame
                            for role, frame in frames.items() if role in ROLE_SLOTS},
                        surface_settings=surfaces or None, margin_px=margin_px, now=moment)


class LiveProjection:
    """Own a receiver, output window and camera child; never touch other sessions."""
    def __init__(self):
        self.active = False
        self.status = '장비 없이 콘텐츠 등록과 리허설을 사용할 수 있습니다.'
        self.error = ''
        self.scene = SceneBindings()
        self.state = PacketState(2.)
        self.profiles = {}
        self.calibration = None
        self.display = None
        self.receiver = None
        self.camera = None
        self.log_handle = None
        self.stop_file = None
        self.folder = None
        self.observer_dir = None
        self.title = 'Gemini | Scenario Projector Output'
        self.width, self.height = 960, 540
        self._created = False
        self._started_at = None
        self.margin_px = 3
        self._surface_editor = None
        self._surface_kind = None
        self._surface_image = None
        self._surface_baselines = {}
        self._planar_content_frames = {}
        self.last_surface_applied = False
        self._target_surfaces = {}
        self._target_surface_identities = {}

    @property
    def targets(self):
        return self.scene.targets

    @property
    def bindings(self):
        return dict(self.scene.bindings)

    def refresh_displays(self):
        return list_displays()

    def start(self, display_index, calibration_path, device_index=0, imgsz=960,
              confidence=.20, recognition_model='broad', fps=30, margin_px=3):
        if self.active:
            raise ValueError('이미 연결 중입니다. 먼저 장비 연결을 종료하세요.')
        self.error = ''
        self.display = choose_display(display_index)
        self.width, self.height = self.display.width, self.display.height
        self.calibration = load_calibration(calibration_path,
                                           projector_size=[self.width, self.height])
        options = dict(device_index=device_index, imgsz=imgsz, confidence=confidence,
                       recognition_model=recognition_model, fps=fps, margin_px=margin_px)
        # Validate all camera options before creating an output window or child.
        build_camera_command(self.calibration, 0, Path('stop'), **options)
        self.margin_px = margin_px
        base = ROOT / 'auto_validation' / 'scenario_sessions'
        base.mkdir(parents=True, exist_ok=True)
        self.folder = Path(tempfile.mkdtemp(prefix=datetime.now().strftime('%Y%m%d_%H%M%S_'), dir=base))
        self.stop_file = self.folder / 'stop'
        self.observer_dir = self.folder / 'observer'
        self.state = PacketState(2.)
        self.scene.clear()
        self.last_surface_applied = False
        self.profiles.clear()
        self._target_surfaces.clear()
        self._target_surface_identities.clear()
        try:
            self.observer_dir.mkdir()
            self.receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.receiver.bind(('127.0.0.1', 0))
            self.receiver.setblocking(False)
            port = self.receiver.getsockname()[1]
            args = SimpleNamespace(width=self.width, height=self.height, fullscreen=True)
            rect = open_output_window(self.title, args, self.display)
            self._created = True
            command = build_camera_command(self.calibration, port, self.stop_file,
                                           observe_dir=self.observer_dir, **options)
            self.log_handle = (self.folder / 'camera.log').open('w', encoding='utf-8')
            self.camera = subprocess.Popen(command, cwd=ROOT, stdout=self.log_handle,
                stderr=subprocess.STDOUT, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'},
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            self.active = True
            self._started_at = time.monotonic()
            self.status = '인식 모델 준비 중입니다. 카메라에서 사물들 선택 → P → 역할 연결 순서로 진행하세요.'
            (self.folder / 'output_ready.json').write_text(json.dumps({
                'mode': 'scenario', 'display': self.display.index, 'window_rect': rect,
                'port': port, 'recognition': options, 'observer_dir': str(self.observer_dir),
                'physical_alignment_verified': False}, indent=2), encoding='utf-8')
        except Exception as exc:
            self.stop()
            self.error = str(exc)
            raise

    def pump(self):
        if not self.active:
            return
        if self.camera is not None and self.camera.poll() is not None:
            code = self.camera.returncode
            log = self.folder / 'camera.log' if self.folder else ''
            self.stop()
            self.error = f'카메라가 종료되었습니다 (코드 {code}). 실행 기록: {log}'
            self.status = self.error
            return
        for _ in range(64):
            try:
                raw, _ = self.receiver.recvfrom(MAX_PACKET_BYTES + 1)
            except BlockingIOError:
                break
            self.state.accept(raw)
        packet = self.state.current()
        self.sync_scene(packet)
        if packet is not None:
            if list(packet['source'][key] for key in ('width', 'height')) != self.calibration['camera_size']:
                self.scene.clear()
                self.profiles.clear()
                self._target_surfaces.clear()
                self._target_surface_identities.clear()
                self.error = '현재 카메라 크기가 보정 파일과 다릅니다. 위치 보정을 다시 진행하세요.'
                self.status = self.error
            elif not self.bindings:
                self.status = f'선택된 사물 {len(self.targets)}개 · 아래에서 역할을 연결하세요.'

    def sync_scene(self, packet):
        """Apply geometry updates, expiring both role and pre-role warp edits."""
        previous_identities = self._target_identities()
        old = set(self.scene.bindings)
        changed = self.scene.sync(packet)
        if changed:
            self.status = '사물 선택 또는 배치 정보가 바뀌었습니다. 역할을 다시 연결하세요.'
        for role in old - set(self.scene.bindings):
            self.profiles.pop(role, None)
        identities = self._target_identities()
        if previous_identities != identities:
            self.last_surface_applied = False
        for object_id in tuple(self._target_surfaces):
            if identities.get(object_id) != self._target_surface_identities.get(object_id):
                self._target_surfaces.pop(object_id, None)
                self._target_surface_identities.pop(object_id, None)
        if self._surface_editor is not None and self._surface_editor.closed:
            self.close_surface_editor(apply=bool(getattr(self._surface_editor, 'applied', False)))
        return changed

    def _target_identities(self):
        packet = self.scene.packet
        return {} if packet is None else {target['id']: (
            packet['session_id'], target_fingerprint(packet, target)) for target in self.targets}

    def bind(self, role, target_id):
        if not self.active:
            raise ValueError('먼저 카메라·프로젝터를 연결하세요.')
        target = next((item for item in self.targets if item['id'] == target_id), None)
        if target is None:
            raise ValueError('선택한 사물이 더 이상 보이지 않습니다.')
        surface = (self._target_surfaces.get(target_id)
                   if self._target_surface_identities.get(target_id) == self._target_identities().get(target_id)
                   else None)
        mask = projected_target_mask(self.scene.packet, target, self.width, self.height,
                                     self.calibration, preview=False, surface_spec=surface)
        if mask is None or not mask.any():
            raise ValueError('이 사물의 외곽선이 프로젝터 출력 범위 밖입니다. 위치 보정을 확인하세요.')
        self.scene.bind(role, target_id)
        self.profiles.pop(role, None)
        if self._target_surface_identities.get(target_id) == self._target_identities().get(target_id):
            if target_id in self._target_surfaces:
                self.profiles[role] = deepcopy(self._target_surfaces[target_id])
        self.status = '역할을 연결했습니다. 실제 빔 출력은 리허설 화면에서 켜세요.'

    def unbind(self, role):
        self.scene.unbind(role)
        self.profiles.pop(role, None)

    def ensure_roles(self, roles):
        if not self.active:
            raise ValueError('카메라·프로젝터가 연결되지 않았습니다. 화면 리허설은 사용할 수 있습니다.')
        missing = [role for role in roles if role not in self.scene.bindings]
        if missing:
            from scenario_project import ROLES
            raise ValueError('사물 역할 연결이 필요합니다: ' + ', '.join(ROLES.get(role, role) for role in missing))

    def load_surface_profile(self, role, path):
        self.ensure_roles([role])
        self.profiles[role] = read_profile(path, self.width, self.height, self.calibration, preview=False)
        self._remember_role_surface(role)
        self.status = '수동 모양 보정을 연결했습니다. 실제 사물 위 위치는 별도로 확인하세요.'

    def _remember_role_surface(self, role):
        object_id = self.scene.bindings.get(role)
        identity = self._target_identities().get(object_id)
        if identity is not None and role in self.profiles:
            self._target_surfaces[object_id] = deepcopy(self.profiles[role])
            self._target_surface_identities[object_id] = identity
            editor = self._surface_editor
            if (editor is not None and not editor.closed
                    and (editor.model.session_id, editor.model.fingerprints.get(object_id)) == identity):
                editor.settings[object_id] = deepcopy(self.profiles[role])
                self._surface_baselines[object_id] = (identity, deepcopy(self.profiles[role]))

    @property
    def surface_active(self):
        return self._surface_editor is not None and not self._surface_editor.closed

    def open_surface_editor(self, parent=None):
        if not self.active:
            raise ValueError('먼저 위치 보정을 마치고 카메라·프로젝터를 연결하세요.')
        if self.surface_active:
            self._surface_editor.root.lift()
            return self._surface_editor
        self.close_surface_editor(apply=False)
        self.last_surface_applied = False
        editor = SurfaceEditor(self.width, self.height, self.calibration, parent=parent)
        self._surface_editor = editor
        self._surface_kind = 'legacy'
        self._surface_image = np.zeros((self.height, self.width, 4), np.uint8)
        self._surface_image[..., 3] = 255
        editor.update(self.scene.packet, self._surface_image, time.monotonic())
        identities = self._target_identities()
        for object_id, spec in self._target_surfaces.items():
            if (object_id in editor.settings
                    and identities.get(object_id) == self._target_surface_identities.get(object_id)):
                editor.settings[object_id] = deepcopy(spec)
        self._surface_baselines = {object_id: (identity, deepcopy(editor.settings.get(object_id)))
                                   for object_id, identity in identities.items()}
        editor._load_fields()
        editor._invalidate()
        self.status = '3단계: 실제 사물 위 격자·원을 보며 네 모서리를 조절하세요. 끝나면 보정 완료를 누르세요.'
        return editor

    def open_planar_editor(self, parent=None, content_frames=None):
        """Edit one object's local plane using the existing camera observer."""
        if not self.active or not self.targets:
            raise ValueError('먼저 카메라에서 사물을 선택하고 P로 고정하세요.')
        if self.surface_active and self._surface_kind == 'planar':
            self._surface_editor.root.lift()
            return self._surface_editor
        self.close_surface_editor(apply=False)
        self.last_surface_applied = False
        from planar_surface_editor import PlanarSurfaceEditor
        identities = self._target_identities()
        initial = {object_id: deepcopy(spec) for object_id, spec in self._target_surfaces.items()
                   if identities.get(object_id) == self._target_surface_identities.get(object_id)}
        editor = PlanarSurfaceEditor(self.width, self.height, self.calibration, parent=parent,
                                     packet=deepcopy(self.scene.packet), observation_dir=self.observer_dir,
                                     initial_settings=initial)
        self._surface_editor = editor
        self._surface_kind = 'planar'
        self._surface_baselines = {object_id: (identity, deepcopy(editor.settings.get(object_id)))
                                   for object_id, identity in identities.items()}
        self._planar_content_frames = {key: np.array(frame, copy=True)
                                       for key, frame in (content_frames or {}).items()}
        self.status = '카메라 원본에서 선택 사물의 앞면과 네 점을 확인하세요. 적용 버튼을 눌러야 저장됩니다.'
        return editor

    def _capture_surface_edits(self):
        """Commit changed drafts only after an explicit apply action."""
        editor = self._surface_editor
        if editor is None:
            return False
        # Match the editor's exact scene identity before accepting its values;
        # a late close must never attach an old edit to newly reused IDs.
        identities = self._target_identities()
        changed = {}
        valid_targets = []
        for object_id, spec in editor.settings.items():
            identity = (editor.model.session_id, editor.model.fingerprints.get(object_id))
            if identities.get(object_id) == identity:
                checked = validate_surface_settings(spec)
                baseline_identity, baseline = self._surface_baselines.get(object_id, (None, None))
                if baseline_identity != identity:
                    if self._surface_kind == 'planar':
                        # Planar editor masks are camera-space. They must never
                        # be interpreted as projector-space default surfaces.
                        continue
                    baseline = default_surface_settings(editor.model.masks[object_id], now=0.)
                valid_targets.append(object_id)
                # Switching a test pattern or restarting its animation is not a
                # replacement for a previously saved object warp.
                compared = {key: value for key, value in checked.items()
                            if key not in ('mode', 'started_at')}
                previous = {key: value for key, value in (validate_surface_settings(baseline) if baseline is not None else {}).items()
                            if key not in ('mode', 'started_at')}
                unchanged = compared == previous
                if unchanged:
                    continue
                changed[object_id] = checked
        for object_id, checked in changed.items():
            self._target_surfaces[object_id] = checked
            self._target_surface_identities[object_id] = identities[object_id]
        for role, object_id in self.scene.bindings.items():
            if (object_id in self._target_surfaces
                    and self._target_surface_identities.get(object_id) == identities.get(object_id)):
                self.profiles[role] = deepcopy(self._target_surfaces[object_id])
        return bool(valid_targets)

    def close_surface_editor(self, apply=False):
        editor = self._surface_editor
        if editor is None:
            return
        self.last_surface_applied = False
        if apply and (self._surface_kind != 'planar' or editor.observation_ready):
            self.last_surface_applied = self._capture_surface_edits()
        self._surface_editor = None
        self._surface_kind = None
        self._surface_image = None
        self._surface_baselines.clear()
        self._planar_content_frames.clear()
        try:
            editor.close()
        finally:
            if self.active and self._created:
                self._present(np.zeros((self.height, self.width, 4), np.uint8))

    def render_surface(self, now=None, content_frames=None):
        if not self.active:
            return None
        if not self.surface_active:
            editor = self._surface_editor
            self.close_surface_editor(apply=bool(getattr(editor, 'applied', False)))
            return self.render({}, enabled=False)
        moment = time.monotonic() if now is None else float(now)
        editor = self._surface_editor
        editor.update(self.scene.packet, self._surface_image, moment)
        if editor.closed:
            self.close_surface_editor(apply=bool(getattr(editor, 'applied', False)))
            return self.render({}, enabled=False)
        if self._surface_kind == 'planar':
            return self._render_planar_surface(editor, moment, content_frames)
        state = PacketState()
        if self.scene.packet is not None:
            if not state.accept(json.dumps(self.scene.packet).encode('utf-8'), now=moment):
                raise ValueError(state.last_error)
        image = render_frame(state, self.width, self.height, self.calibration,
                             preview=False, effect='grid', surface_settings=editor.settings,
                             margin_px=self.margin_px, now=moment)
        if editor.paused:
            image[..., :3] = 0
        self._surface_image = image
        self._present(image)
        return image

    def _render_planar_surface(self, editor, moment, content_frames=None):
        image = np.zeros((self.height, self.width, 4), np.uint8)
        image[..., 3] = 255
        preview = editor.preview_settings
        selected_id = editor.selected_id
        identities = self._target_identities()
        identity = (editor.model.session_id, editor.model.fingerprints.get(selected_id))
        target = next((target for target in self.targets if target['id'] == selected_id), None)
        if (not editor.paused and editor.observation_ready and target is not None
                and identities.get(selected_id) == identity and selected_id in preview):
            # Only this target enters the renderer; absent per-target settings
            # would otherwise fall back to a default grid on unrelated objects.
            packet = deepcopy(self.scene.packet)
            packet.pop('targets', None)
            selected = deepcopy(target)
            selected.pop('content_id', None)
            packet.update(version=1, target=selected)
            state = PacketState()
            if not state.accept(json.dumps(packet).encode('utf-8'), now=moment):
                raise ValueError(state.last_error)
            frames = self._planar_content_frames if content_frames is None else content_frames
            role = next((role for role, object_id in self.scene.bindings.items()
                         if object_id == selected_id), None)
            content = frames.get(role, frames.get('__default__'))
            image = render_frame(state, self.width, self.height, self.calibration,
                                 preview=False, effect='grid', content_frame=content,
                                 surface_settings={selected_id: preview[selected_id]},
                                 margin_px=self.margin_px, now=moment)
        self._surface_image = image
        self._present(image)
        return image

    def export_role_profiles(self):
        """Return persistent geometry values; camera target IDs stay session-local."""
        return {role: make_profile(spec, self.width, self.height, self.calibration)
                for role, spec in self.profiles.items() if role in self.scene.bindings}

    def apply_role_profiles(self, profiles, *, overwrite=False):
        """Restore compatible saved profiles only to explicitly bound roles.

        Fresh edits in the current scene win by default. The caller owns the
        physical-placement confirmation; this method never binds a target.
        """
        if not isinstance(profiles, dict) or any(role not in ROLE_SLOTS for role in profiles):
            raise ValueError('저장된 사물별 모양 보정 목록을 확인하세요.')
        checked = {role: parse_profile(data, self.width, self.height, self.calibration)
                   for role, data in profiles.items()}
        applied = []
        for role, spec in checked.items():
            if role in self.scene.bindings and (overwrite or role not in self.profiles):
                self.profiles[role] = spec
                self._remember_role_surface(role)
                applied.append(role)
        return applied

    def _present(self, image):
        cv2.imshow(self.title, cv2.cvtColor(image, cv2.COLOR_RGBA2BGR))
        key = cv2.waitKey(1) & 255
        if key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(self.title, cv2.WND_PROP_VISIBLE) < 1:
            self.stop()

    def render(self, frames, enabled=False):
        if not self.active:
            return None
        image = render_roles(self.scene, frames, self.width, self.height, self.calibration,
                             enabled=enabled, profiles=self.profiles, margin_px=self.margin_px)
        self._present(image)
        return image

    def stop(self):
        self.active = False
        self.last_surface_applied = False
        cleanup_errors = []
        try:
            self.close_surface_editor(apply=False)
        except (OSError, ValueError, RuntimeError, cv2.error) as exc:
            cleanup_errors.append(str(exc))
        self.scene.clear()
        self.profiles.clear()
        self._target_surfaces.clear()
        self._target_surface_identities.clear()
        if self._created:
            try:
                cv2.imshow(self.title, np.zeros((self.height, self.width, 3), np.uint8))
                cv2.waitKey(1)
                cv2.destroyWindow(self.title)
            except cv2.error:
                pass
            self._created = False
        try:
            if self.stop_file is not None:
                try:
                    self.stop_file.touch(exist_ok=True)
                except OSError as exc:
                    cleanup_errors.append(str(exc))
            if self.camera is not None:
                try:
                    self.camera.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.camera.terminate()
                    try:
                        self.camera.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self.camera.kill()
                        self.camera.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired) as exc:
            cleanup_errors.append(str(exc))
        finally:
            self.camera = None
            if self.log_handle is not None:
                try:
                    self.log_handle.close()
                except OSError as exc:
                    cleanup_errors.append(str(exc))
                self.log_handle = None
            if self.receiver is not None:
                try:
                    self.receiver.close()
                except OSError as exc:
                    cleanup_errors.append(str(exc))
                self.receiver = None
        self.status = '장비 연결 종료 · 콘텐츠와 시나리오 설정은 유지됩니다.'
        if cleanup_errors:
            self.error = '연결 정리 중 확인 필요: ' + '; '.join(cleanup_errors)
            self.status = self.error

    def close(self):
        self.stop()

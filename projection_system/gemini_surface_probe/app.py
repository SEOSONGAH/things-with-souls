"""Automatic RGB-D body candidates with XYZ, normals and depth diagnostics."""
from __future__ import annotations
import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import textwrap
import time
import cv2
import numpy as np
from auto_segment import Segmenter
from object_selection import ObjectTracker, choose_default
from mask_refinement import refine_mask
from body_target import body_from_mask
from camera import CameraSource
from depth_candidates import measure_candidates
from rgbd_io import copy_frame, has_depth, save_rgbd, load_rgbd
from rgb_camera import RGBFrame, RGBSource, list_devices
from rgb_target import candidates_from_mask
from manual_experiment import ExperimentSession
from projection_bridge import (ProjectionPublisher, projection_region, build_packet, encode_packet,
                               build_multi_packet, MAX_TARGETS)
from live_camera_feed import CameraObservationWriter

ROOT = Path(__file__).resolve().parent
WINDOW = 'Gemini 2 | RGB-D Aim Candidates'
COLORS = {'L': (255, 170, 70), 'C': (40, 235, 255), 'R': (220, 110, 245)}
BODY_CLASSES = {'cup', 'bottle', 'vase', 'mug', 'tumbler'}


def write_png(path, image):
    ok, encoded = cv2.imencode('.png', image)
    if not ok:
        raise OSError(f'Could not encode {path}')
    encoded.tofile(str(path))


class AutoAimUI:
    def __init__(self, args, segmenter):
        self.args, self.segmenter = args, segmenter
        self.tracker = ObjectTracker()
        self.frame = None
        self.objects, self.targets = [], {}
        self.refined_masks, self.refinement = {}, {}
        self.body_regions, self.aim_masks = {}, {}
        self.depth_estimates = {}
        self.depth_view = False
        self.forced_body_ids = set()
        self.analysis_ms = 0.0
        self.selected_id, self.selected = None, 'C'
        self.frozen = self.static = self.show_mask = False
        self.inset, self.row_fraction = args.inset, args.row
        self.display_scale = 1.0
        self.view_width = self.view_height = 0
        self.message = 'Automatic detection. Click a recognized object to hold it.'
        self.source_message = ''
        self.experiment = None
        self.experiment_stage = 'done'
        self.experiment_ratings = {}
        self.projection = None
        self.projection_buttons = []
        self.pending_key = None
        self.selected_ids = set()
        self.media_assignments = {}
        self.media_library = {}
        self.multi_notice = ''
        if getattr(args, 'media_library', None) is not None:
            from projection_library import load_media_library
            self.media_library = load_media_library(args.media_library)

    @property
    def target(self):
        return self.targets.get(self.selected_id)

    @property
    def projection_mode(self):
        return getattr(self.args, 'projection_mode', False)

    @property
    def multi_object(self):
        return self.projection_mode and getattr(self.args, 'multi_object', False)

    @property
    def selection_ready(self):
        return (bool(self.selected_ids) and all(self.outline_ready(i) for i in self.selected_ids)
                if self.multi_object else self.outline_ready())

    def outline_ready(self, object_id=None):
        try:
            projection_region(self, self.selected_id if object_id is None else object_id,
                              validate_outline=True)
            return True
        except ValueError:
            return False

    def clear_projection(self):
        if self.projection is not None:
            self.projection.disarm()
            self.projection.publish(self, force=True)

    def hold_object(self, object_id):
        if self.multi_object:
            if object_id not in self.selected_ids and not self.outline_ready(object_id):
                self.multi_notice = '전체 외곽선을 확인할 수 없는 사물입니다. 다시 인식해 주세요.'
                return
            if object_id not in self.selected_ids and len(self.selected_ids) >= MAX_TARGETS:
                self.multi_notice = '최대 8개까지 선택할 수 있습니다. 선택한 사물을 다시 누르면 제외됩니다.'
                return
            self.clear_projection()
            self.frozen = True
            if object_id in self.selected_ids:
                self.selected_ids.remove(object_id)
                self.media_assignments.pop(object_id, None)
            else:
                self.selected_ids.add(object_id)
                if self.media_library:
                    self.media_assignments[object_id] = sorted(self.media_library)[0]
            self.selected_id = object_id if object_id in self.selected_ids else next(iter(sorted(self.selected_ids)), None)
            self.multi_notice = ('선택을 바꿨습니다. 영상 연결을 확인한 뒤 출력 시작을 누르세요.'
                                 if self.projection is not None else
                                 '선택한 사물의 노란 선을 확인하고, 확인 완료로 제어창에 돌아가세요.')
            return
        if self.projection_mode and object_id != self.selected_id:
            self.clear_projection()
        self.selected_id, self.frozen = object_id, True
        self.message = (f'Held object #{object_id}. P: start/stop output. SPACE: reacquire after movement.'
                        if self.projection is not None else
                        f'Held object #{object_id}. Camera preview only. Return to the control panel for step 2: calibration.')

    def analyze(self, frame):
        if self.frozen:
            return
        # Own exactly the frame submitted to inference; never mix new RGB and old masks.
        owned = copy_frame(frame)
        started = time.perf_counter()
        detections = self.segmenter.predict(owned.color_bgr)
        if self.projection_mode:
            from projection_bridge import validate_object_outline
            complete = []
            for detection in detections:
                try:
                    validate_object_outline(detection.mask, owned.color_bgr.shape,
                                            validate_contours=True)
                except ValueError:
                    continue
                complete.append(detection)
            detections = complete
        elif any(d.mask.shape != owned.color_bgr.shape[:2] for d in detections):
            raise ValueError('Object mask and analyzed RGB image sizes must match.')
        self.frame = owned
        self.objects = self.tracker.update(detections)
        if self.projection_mode:
            current_ids = {obj.track_id for obj in self.objects}
            self.selected_ids.intersection_update(current_ids)
            self.media_assignments = {key: value for key, value in self.media_assignments.items()
                                      if key in current_ids}
        self.refined_masks, self.refinement = {}, {}
        for obj in self.objects:
            mask, details = ((obj.detection.mask.copy(), {'status': 'disabled'}) if self.args.no_refine
                             else refine_mask(owned.color_bgr, obj.detection.mask))
            self.refined_masks[obj.track_id], self.refinement[obj.track_id] = mask, details
        self.forced_body_ids.intersection_update(obj.track_id for obj in self.objects)
        self.prepare_aim_masks()
        self.update_candidates()
        if self.projection_mode and not self.outline_ready():
            eligible = [obj.track_id for obj in self.objects if self.outline_ready(obj.track_id)]
            chosen = choose_default(self.objects, self.frame.color_bgr.shape, eligible)
            self.selected_id = chosen.track_id if chosen else None
        self.analysis_ms = (time.perf_counter() - started) * 1000
        self.message = ('Automatic outlines ready. Click object or press 1/2/3 to hold for aiming.' if self.objects
                        else 'No supported object found. Move an object into view or improve lighting.')
        if self.projection_mode:
            self.message = ('Object outlines ready. Click an object to hold it.' if self.objects
                            else 'No supported object found. Show the complete object and improve lighting.')

    def prepare_aim_masks(self):
        self.body_regions, self.aim_masks = {}, {}
        for obj in self.objects:
            if obj.detection.class_name.casefold() in BODY_CLASSES or obj.track_id in self.forced_body_ids:
                body = body_from_mask(obj.detection.mask, color_bgr=self.frame.color_bgr)
                self.body_regions[obj.track_id] = body
                # Retain observed holes, but never let their absence restore a handle.
                self.aim_masks[obj.track_id] = (cv2.bitwise_and(body.mask, self.refined_masks[obj.track_id])
                                                if body.valid else np.zeros_like(obj.detection.mask))
            else:
                self.aim_masks[obj.track_id] = self.refined_masks[obj.track_id]

    def update_candidates(self):
        self.targets = {obj.track_id: candidates_from_mask(self.aim_masks[obj.track_id],
                        row_fraction=self.row_fraction, edge_inset=self.inset) for obj in self.objects}
        for key, body in self.body_regions.items():
            target = self.targets[key]
            target.metrics['aim_region'] = 'tumbler_body'
            target.metrics['body_extraction'] = body.to_dict()
            if not body.valid:
                target.valid, target.status, target.reason = False, body.status, body.reason
                target.candidates = {}
            elif target.valid:
                target.reason = 'L/C/R use the estimated tumbler body; handle and handle opening are excluded.'
        # A cropped silhouette cannot define the center/edges of the whole object.
        for obj in self.objects:
            raw = obj.detection.mask
            x0, y0, x1, y1 = obj.detection.bbox_xyxy
            h, w = raw.shape
            clipped = (np.any(raw[[0, -1], :]) or np.any(raw[:, [0, -1]])
                       or x0 <= 1 or y0 <= 1 or x1 >= w - 1 or y1 >= h - 1)
            if clipped:
                target = self.targets[obj.track_id]
                target.valid, target.status = False, 'clipped_object'
                target.candidates = {}
                target.reason = 'Object touches image border. Show the entire object to create aiming candidates.'
        eligible = [key for key, target in self.targets.items() if target.valid]
        if self.selected_id not in self.targets:
            chosen = choose_default(self.objects, self.frame.color_bgr.shape, eligible) if self.frame else None
            self.selected_id = chosen.track_id if chosen else None
        self.depth_estimates = {}
        if self.frame is not None and has_depth(self.frame):
            for key, target in self.targets.items():
                self.depth_estimates[key] = measure_candidates(
                    self.frame.points_m, target.mask, target.candidates,
                    radius_px=self.args.radius, max_depth_jump_m=self.args.depth_jump_mm / 1000,
                    max_residual_m=self.args.max_residual_mm / 1000)

    def resume(self):
        if self.experiment is not None and self.experiment.active:
            self.message = 'Experiment is fixed. X ends it before changing the scene.'
            return
        if self.static:
            self.message = 'Saved image is fixed. Launch without --image for live RGB.'
            return
        if self.projection_mode:
            self.clear_projection()
        self.frozen = False
        self.frame = None
        self.objects, self.targets = [], {}
        self.refined_masks, self.refinement = {}, {}
        self.body_regions, self.aim_masks = {}, {}
        self.depth_estimates = {}
        self.forced_body_ids.clear()
        self.selected_id = None
        self.selected_ids.clear()
        self.media_assignments.clear()
        self.multi_notice = ''
        self.tracker.update([])
        self.message, self.source_message = 'Live recognition resumed.', ''

    def mouse(self, event, x, y, flags, param):
        if self.experiment is not None:
            return
        if event != cv2.EVENT_LBUTTONDOWN or self.frame is None:
            return
        if self.projection_mode:
            for (left, top, right, bottom), key, enabled in self.projection_buttons:
                if left <= x <= right and top <= y <= bottom:
                    if enabled:
                        self.pending_key = key
                    return
        if not (0 <= x < self.view_width and 0 <= y < self.view_height):
            return
        u, v = int(x / self.display_scale), int(y / self.display_scale)
        hits = [obj for obj in self.objects if self.refined_masks[obj.track_id][v, u] > 0
                and (not self.projection_mode or self.outline_ready(obj.track_id))]
        if hits:
            obj = min(hits, key=lambda item: np.count_nonzero(item.detection.mask))
            if self.projection_mode:
                self.hold_object(obj.track_id)
                return
            self.selected_id, self.frozen = obj.track_id, True
            self.message = f'Held #{obj.track_id} {obj.detection.class_name}. Select 1/2/3; aim by hand.'

    def handle_key(self, key):
        if self.multi_object and ord('1') <= key <= ord('8'):
            selected = sorted(self.selected_ids)
            index = key - ord('1')
            if index < len(selected):
                self.cycle_object_media(selected[index])
            return
        if key in (ord('p'), ord('P')):
            if self.projection is None:
                self.message = ('Camera preview only. Return to the control panel for step 2: calibration.'
                                if self.projection_mode else
                                'Projection link is off. Restart with --project to enable it.')
                return
            if self.multi_object:
                if self.projection.active_ids:
                    self.clear_projection()
                    self.multi_notice = '모든 사물의 출력을 중지했습니다.'
                elif self.selection_ready:
                    self.frozen = True
                    self.projection.toggle_many(self.selected_ids)
                    self.projection.publish(self, force=True)
                    self.multi_notice = '선택한 사물들로 전송 중입니다. 실제 빛의 위치를 확인하세요.'
                else:
                    self.multi_notice = '원하는 사물을 먼저 클릭해서 선택하세요.'
                return
            if not self.outline_ready():
                self.projection.armed_id = None
                self.message = 'Projection cleared. Select an object with a valid outline before P.'
            else:
                if self.projection_mode and not self.frozen:
                    self.hold_object(self.selected_id)
                self.projection.toggle(self.selected_id)
                self.message = ('Projection stopped.' if self.projection.armed_id is None else
                                f'Projection armed for object #{self.selected_id}. P stops; keep held scene fixed.')
            self.projection.publish(self, force=True)
            return
        if self.projection_mode:
            if key == 32:
                if self.frozen:
                    self.resume()
                    return 'resumed'
                self.frozen = True
                self.message = 'Camera frame held. Keep the object fixed. P starts/stops projection.'
            elif key == 9 and self.objects:
                ids = [obj.track_id for obj in self.objects if self.outline_ready(obj.track_id)]
                if not ids:
                    return
                index = ids.index(self.selected_id) if self.selected_id in ids else -1
                self.hold_object(ids[(index + 1) % len(ids)])
            elif key in (ord('s'), ord('S')):
                self.frozen = True
                self.save_projection_snapshot()
            elif key in (ord('m'), ord('M')):
                self.show_mask = not self.show_mask
            return
        if key in (ord('e'), ord('E')):
            self.start_experiment()
            return
        if self.experiment is not None and key not in (ord('m'), ord('M'), ord('d'), ord('D')):
            return self.handle_experiment_key(key)
        if key == 32:
            if self.frozen:
                self.resume()
                return 'resumed'
            self.frozen = True
            self.message = 'Analyzed RGB frame held. SPACE resumes live recognition.'
        elif key in (ord('1'), ord('2'), ord('3')) and self.target is not None and self.target.valid:
            self.selected = {'1': 'L', '2': 'C', '3': 'R'}[chr(key)]
            self.frozen = True
            self.message = f'Held candidate {self.selected}. Aim by hand; S saves trial.'
        elif key == 9 and self.objects:
            ids = [obj.track_id for obj in self.objects]
            index = ids.index(self.selected_id) if self.selected_id in ids else -1
            self.selected_id, self.frozen = ids[(index + 1) % len(ids)], True
            self.message = f'Held object #{self.selected_id}. TAB selects next object.'
        elif key in (ord('s'), ord('S')):
            self.frozen = True
            self.save()
        elif key in (ord('m'), ord('M')):
            self.show_mask = not self.show_mask
            self.depth_view = False
        elif key in (ord('d'), ord('D')):
            if self.frame is not None and has_depth(self.frame):
                self.depth_view = not self.depth_view
                self.show_mask = False
            else:
                self.message = 'No depth in this input. Start default camera mode or replay an RGB-D capture.'
        elif key in (ord('t'), ord('T')) and self.selected_id is not None:
            self.frozen = True
            self.forced_body_ids.add(self.selected_id)
            self.prepare_aim_masks()
            self.update_candidates()
            self.message = 'Tumbler body mode applied to selected object. Verify the green body outline.'
        elif key in (ord('['), ord(']')):
            self.frozen = True
            self.inset = round(float(np.clip(self.inset + (.025 if key == ord(']') else -.025), .05, .35)), 3)
            self.update_candidates()
        elif key in (ord('j'), ord('J'), ord('k'), ord('K')):
            self.frozen = True
            self.row_fraction = round(float(np.clip(self.row_fraction + (.05 if chr(key).lower() == 'j' else -.05), .1, .9)), 3)
            self.update_candidates()

    def start_experiment(self):
        if self.experiment is not None and self.experiment.active:
            self.message = 'Experiment already running. Follow the current trial or X to end.'
            return
        if self.frame is None or not has_depth(self.frame):
            self.message = 'Experiment needs RGB-D. Start without --rgb-only or open an RGB-D replay.'
            return
        if self.target is None or not self.target.valid or set(self.target.candidates) != {'L', 'C', 'R'}:
            self.message = 'Select an object with a valid L/C/R row before pressing E.'
            return
        measurements = self.depth_estimates.get(self.selected_id, {})
        if set(measurements) != {'L', 'C', 'R'}:
            self.message = 'Candidate depth diagnostics are missing. Analyze a new RGB-D frame.'
            return
        self.frozen = True
        previous = self.experiment
        self.experiment = None
        try:
            # One owned RGB-D snapshot is shared by all trials; never remeasure mid-session.
            folder = self.save()
            obj = next(obj for obj in self.objects if obj.track_id == self.selected_id)
            context = {
                'snapshot_files': {'candidates': 'candidates.json', 'rgbd': 'frame.npz',
                                   'rgbd_metadata': 'rgbd_frame.json', 'color': 'color.png',
                                   'overlay': 'overlay.png'},
                'selected_object_id': self.selected_id, 'object': obj.detection.to_dict(),
                'body_mode_forced': self.selected_id in self.forced_body_ids,
                'target': self.target.to_dict(), 'camera': self.frame.metadata,
                'settings': {'row_fraction': self.row_fraction, 'edge_inset_fraction': self.inset,
                             'normal_radius_px': self.args.radius, 'depth_jump_mm': self.args.depth_jump_mm,
                             'max_residual_mm': self.args.max_residual_mm},
                'note': self.args.note, 'speaker_actuation': 'manual', 'audio_playback': 'external_manual',
                'actual_beam_hit_verified': False,
                'limitations': 'Frozen camera measurements, not speaker angles or verified acoustic hit points. '
                               'Keep camera, object, speaker position and listener position fixed.',
            }
            self.experiment = ExperimentSession.create(
                folder, candidates={key: value.to_dict() for key, value in measurements.items()},
                context=context, repetitions=self.args.experiment_repeats, seed=self.args.experiment_seed)
        except (ValueError, RuntimeError, OSError):
            self.experiment = previous
            raise
        self.next_experiment_trial()
        print(f'Manual comparison started: {self.experiment.folder / "experiment.json"}', flush=True)

    def next_experiment_trial(self):
        self.experiment_ratings = {}
        if self.experiment.active:
            self.experiment_stage = 'aim'
            self.selected = self.experiment.current_candidate
            self.message = f'Trial {self.experiment.current_index + 1}/{self.experiment.total}: aim at {self.selected}, listen, ENTER to rate.'
        else:
            self.experiment_stage = 'done'
            self.message = 'Experiment finished and saved. X returns to candidates; E starts a new session.'

    def handle_experiment_key(self, key):
        session = self.experiment
        if not session.active:
            if key in (ord('x'), ord('X'), 32):
                self.experiment = None
                self.experiment_ratings = {}
                self.message = 'Experiment saved. Frame is held; SPACE resumes recognition.'
                if key == 32 and not self.static:
                    self.resume()
                    return 'resumed'
            return
        if key in (ord('x'), ord('X')):
            session.abort()
            self.experiment_stage = 'done'
            self.message = 'Experiment ended. Confirmed trials saved; unfinished ratings were not submitted.'
        elif key in (ord('f'), ord('F')) and self.experiment_stage == 'aim':
            session.skip_trial(reason='aiming_failed')
            self.next_experiment_trial()
        elif key in (8, 127):
            steps = ['aim', 'source', 'object_voice', 'clarity', 'review']
            fields = {'source': 'perceived_source', 'object_voice': 'object_voice_rating',
                      'clarity': 'clarity_rating'}
            index = max(0, steps.index(self.experiment_stage) - 1)
            self.experiment_stage = steps[index]
            for step in steps[index:]:
                self.experiment_ratings.pop(fields.get(step), None)
            self.message = 'Returned to previous step. Follow the question in the right panel.'
        elif key in (10, 13):
            if self.experiment_stage == 'aim':
                self.experiment_stage = 'source'
                self.message = 'Where did the voice seem to come from? Choose 1-4.'
            elif self.experiment_stage == 'review':
                session.record_trial(**self.experiment_ratings)
                self.next_experiment_trial()
        elif ord('1') <= key <= ord('5'):
            number = key - ord('0')
            if self.experiment_stage == 'source' and number <= 4:
                self.experiment_ratings['perceived_source'] = ('object', 'speaker', 'wall_table', 'unclear')[number - 1]
                self.experiment_stage = 'object_voice'
                self.message = 'Rate the impression that the object is speaking: 1-5.'
            elif self.experiment_stage == 'object_voice':
                self.experiment_ratings['object_voice_rating'] = number
                self.experiment_stage = 'clarity'
                self.message = 'Rate speech clarity: 1-5.'
            elif self.experiment_stage == 'clarity':
                self.experiment_ratings['clarity_rating'] = number
                self.experiment_stage = 'review'
                self.message = 'Review ratings. ENTER saves and advances; BACKSPACE corrects the last answer.'
        elif key in (ord('s'), ord('S')):
            self.message = 'Each confirmed trial is saved automatically. ENTER on review submits ratings.'
        elif key != 255:
            self.message = 'Experiment locks object, row and candidates. Follow prompts; X ends this session.'

    def close_experiment(self):
        if self.experiment is not None and self.experiment.active:
            self.experiment.abort(reason='application_closed', status='interrupted')
            self.experiment_stage = 'done'

    def render_experiment_panel(self, line):
        session = self.experiment
        line('MANUAL LISTENING COMPARISON', (90, 200, 255), .60, 32)
        line('FIXED RGB-D / object, camera and positions must stay fixed', (90, 220, 150), .36, 25)
        line(f'Recorded {session.current_index}/{session.total} | {session.status}', gap=27)
        if not session.active:
            data = session.to_dict()
            completed = sum(trial['status'] == 'completed' for trial in data['trials'])
            skipped = sum(trial['status'] == 'skipped' for trial in data['trials'])
            line(f'Rated: {completed}   Skipped: {skipped}   Remaining: {session.total-session.current_index}')
            line('Saved: experiment.json + fixed RGB-D snapshot', size=.42)
            for chunk in textwrap.wrap(session.folder.name, 65):
                line(chunk, size=.40, gap=20)
            line('X: return to held candidates', gap=26)
            line('E: new experiment on this saved frame' if self.static else 'SPACE: resume live   E: new experiment', gap=26)
            line('Unsubmitted ratings are not counted as listening results.', size=.38)
            return
        name = session.current_candidate
        measurement = self.depth_estimates[self.selected_id][name]
        line(f'Trial {session.current_index+1}/{session.total}    AIM: {name}', COLORS[name], .85, 38)
        line(f'RGB pixel: {measurement.pixel}', COLORS[name], .46, 25)
        flags = f'Depth {"YES" if measurement.depth_valid else "NO"} / Surface {"YES" if measurement.surface_valid else "NO"} / Normal {"YES" if measurement.normal_valid else "NO"}'
        line(flags, size=.43, gap=24)
        xyz = '--' if measurement.point_m is None else ', '.join(f'{v:+.4f}' for v in measurement.point_m)
        normal = '--' if measurement.normal is None else ', '.join(f'{v:+.4f}' for v in measurement.normal)
        line('XYZ m: ' + xyz, size=.46, gap=24)
        line('n: ' + normal, size=.46, gap=24)
        if not measurement.normal_valid or not measurement.surface_valid:
            for chunk in textwrap.wrap(measurement.reason, 65)[:3]:
                line(chunk, (100, 180, 245), .40, 19)
        line('Same audio and volume; manually aim and play audio.', size=.40, gap=28)
        stage = self.experiment_stage
        line({'aim': '1. AIM AND LISTEN', 'source': '2. PERCEIVED SOUND SOURCE',
              'object_voice': '3. OBJECT VOICE RATING', 'clarity': '4. SPEECH CLARITY',
              'review': '5. REVIEW BEFORE SAVING'}[stage], (90, 220, 150), .55, 31)
        if stage == 'aim':
            line('ENTER: finished listening, enter ratings')
            line('F: could not aim / skip this trial (no rating)')
        elif stage == 'source':
            line('1: object    2: speaker')
            line('3: wall / table    4: unclear')
        elif stage == 'object_voice':
            line('How strongly did the object seem to speak?', size=.44)
            line('1: not at all       5: very strongly')
            line('Press 1-5')
        elif stage == 'clarity':
            line('How clear was the speech?', size=.44)
            line('1: unintelligible       5: very clear')
            line('Press 1-5')
        else:
            line('Source: ' + self.experiment_ratings['perceived_source'])
            line(f'Object voice: {self.experiment_ratings["object_voice_rating"]}/5')
            line(f'Clarity: {self.experiment_ratings["clarity_rating"]}/5')
            line('ENTER: save this trial and show the next candidate', (90, 220, 150), .42)
        if stage not in ('aim', 'review'):
            source = self.experiment_ratings.get('perceived_source')
            if source:
                line('Selected source: ' + source, (150, 175, 205), .40)
        line('BACKSPACE: previous step / correct rating', size=.43, gap=25)
        line('X: end session   D: depth   M: mask', size=.43, gap=25)
        line('Q / ESC: quit and save interrupted status', size=.43, gap=25)
        line('Each confirmed trial is saved automatically.', (150, 175, 205), .41, 23)
        line('XYZ / n are camera measurements; actual beam hit is unverified.', (150, 175, 205), .35, 23)

    def cycle_object_media(self, object_id):
        if object_id not in self.selected_ids:
            return
        slots = sorted(self.media_library)
        if len(slots) < 2:
            self.multi_notice = '다른 영상은 제어창 설정에서 B~H에 등록한 뒤 다시 실행하세요.'
            return
        self.clear_projection()
        current = self.media_assignments.get(object_id)
        self.media_assignments[object_id] = slots[(slots.index(current) + 1) % len(slots)] if current in slots else slots[0]
        self.multi_notice = ('영상을 바꿨습니다. 출력 시작을 누르면 새 연결로 함께 재생됩니다.'
                             if self.projection is not None else
                             '영상 연결을 확인했습니다. 3단계에서 출력할 사물과 영상을 다시 선택하세요.')

    def selection_packet(self, session_id, sequence):
        if self.multi_object:
            return build_multi_packet(self, session_id=session_id, sequence=sequence,
                                      object_ids=sorted(self.selected_ids))
        return build_packet(self, session_id=session_id, sequence=sequence, object_id=self.selected_id)

    def camera_points_preview(self):
        """Preview the same contour clipping in camera coordinates, not a calibration."""
        from projection_render import PacketState, render_frame
        if not hasattr(self, '_points_state'):
            self._points_state, self._points_sequence = PacketState(), 0
        packet = self.selection_packet('camera-overlay', self._points_sequence)
        self._points_sequence += 1
        self._points_state.accept(encode_packet(packet))
        h, w = self.frame.color_bgr.shape[:2]
        return render_frame(self._points_state, w, h, preview=True, effect='points',
                            point_radius=self.args.point_radius, margin_px=self.args.margin_px)

    def render_object_projection(self):
        h, w = self.frame.color_bgr.shape[:2]
        self.display_scale = min(1., self.args.view_width / w)
        self.view_width, self.view_height = round(w * self.display_scale), round(h * self.display_scale)
        view = self.frame.color_bgr.copy()
        if self.show_mask:
            view[:] = 0
            ids = self.selected_ids if self.multi_object else (self.selected_id,)
            for object_id in ids:
                if self.outline_ready(object_id):
                    mask, _ = projection_region(self, object_id)
                    view[mask > 0] = (55, 55, 55)
        points = self.camera_points_preview()
        lit = np.any(points[..., :3] > 0, axis=2)
        view[lit] = points[..., :3][lit, ::-1]
        for obj in self.objects:
            if not self.outline_ready(obj.track_id):
                continue
            mask = self.refined_masks[obj.track_id]
            contours, _ = cv2.findContours(mask, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
            selected = obj.track_id in self.selected_ids if self.multi_object else obj.track_id == self.selected_id
            color = (30, 235, 255) if selected else (80, 210, 80)
            cv2.drawContours(view, contours, -1, color, 2)
            x0, y0 = (max(0, int(v)) for v in obj.detection.bbox_xyxy[:2])
            # Broad segmentation labels are often semantically wrong; selection
            # identifies a silhouette, while diagnostics retain class and score.
            label = f'#{obj.track_id}'
            if self.multi_object and selected:
                label += ' | ' + self.media_assignments.get(obj.track_id, 'selected')
            cv2.putText(view, label, (x0, max(16, y0 - 7)), cv2.FONT_HERSHEY_SIMPLEX, .48, color, 1, cv2.LINE_AA)
        canvas = np.full((max(670, self.view_height + 115), self.view_width + 440, 3), (24, 26, 31), np.uint8)
        canvas[:self.view_height, :self.view_width] = cv2.resize(view, (self.view_width, self.view_height))
        from projection_guidance import draw_object_guidance
        return draw_object_guidance(self, canvas, bool(lit.any()))

    def save_projection_snapshot(self, allow_empty=False):
        if self.frame is None or (not allow_empty and not self.selection_ready):
            self.message = 'Select an object with a complete outline before saving.'
            return None
        when = datetime.now().astimezone()
        folder = self.args.output / (when.strftime('%Y%m%d_%H%M%S_%f') + '_projection')
        folder.mkdir(parents=True, exist_ok=False)
        packet = self.selection_packet('saved-outline', 0)
        write_png(folder / 'color.png', self.frame.color_bgr)
        write_png(folder / 'overlay.png', self.render_object_projection())
        write_png(folder / 'points_camera.png', cv2.cvtColor(self.camera_points_preview(), cv2.COLOR_RGBA2BGRA))
        objects = []
        for obj in self.objects:
            file_name = f'object_mask_{obj.track_id}.png'
            write_png(folder / file_name, self.refined_masks[obj.track_id])
            objects.append({'id': obj.track_id, **obj.detection.to_dict(), 'mask_file': file_name,
                            'outline_ready': self.outline_ready(obj.track_id)})
        record = {'mode': 'object_boundary_projection', 'saved_at': when.isoformat(),
                  'camera': self.frame.metadata, 'selected_object_id': self.selected_id,
                  'objects': objects, 'packet': packet, 'physical_alignment_verified': False,
                  'point_preview_coordinates': 'camera image pixels',
                  'settings': {'point_radius': self.args.point_radius, 'margin_px': self.args.margin_px,
                               'project_region': self.args.project_region},
                  'model': self.segmenter.model_info}
        if self.multi_object:
            record.update(selected_object_ids=sorted(self.selected_ids),
                          media_assignments=self.media_assignments,
                          media_library={slot: str(path) for slot, path in self.media_library.items()})
        (folder / 'projection.json').write_text(json.dumps(record, ensure_ascii=False, indent=2,
                                                           allow_nan=False), encoding='utf-8')
        self.message = f'Saved object outline and camera preview: {folder.name}'
        print(f'Saved projection snapshot: {folder}', flush=True)
        return folder

    def render(self):
        assert self.frame is not None
        if self.projection_mode:
            return self.render_object_projection()
        h, w = self.frame.color_bgr.shape[:2]
        self.display_scale = min(1.0, self.args.view_width / w)
        self.view_width, self.view_height = round(w * self.display_scale), round(h * self.display_scale)
        view = np.zeros_like(self.frame.color_bgr) if self.show_mask else self.frame.color_bgr.copy()
        if self.depth_view and has_depth(self.frame):
            depth = self.frame.depth_m
            valid_depth = np.isfinite(depth) & (depth > 0)
            scaled = np.zeros(depth.shape, np.uint8)
            scaled[valid_depth] = np.clip((depth[valid_depth] - .2) / 1.8 * 255, 0, 255).astype(np.uint8)
            view = cv2.applyColorMap(255 - scaled, cv2.COLORMAP_TURBO)
            view[~valid_depth] = 0
        for obj in self.objects:
            target = self.targets[obj.track_id]
            active = obj.track_id == self.selected_id
            outline = (80, 245, 120) if active else (160, 190, 180)
            object_mask = self.refined_masks[obj.track_id]
            full_contours, _ = cv2.findContours(object_mask.copy(), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(view, full_contours, -1, (135, 145, 155), 1)
            if obj.track_id in self.body_regions:
                excluded = (object_mask > 0) & (self.aim_masks[obj.track_id] == 0)
                if self.show_mask:
                    view[excluded] = (40, 90, 160)
                elif active:
                    tint = np.full_like(view, (30, 130, 245))
                    view[excluded] = cv2.addWeighted(view, .65, tint, .35, 0)[excluded]
            if self.show_mask:
                view[target.mask > 0] = (100, 145, 110) if active else (65, 75, 65)
            cv2.drawContours(view, target.contours, -1, outline, 2 if active else 1)
            cv2.drawContours(view, target.holes, -1, (80, 120, 250), 1)
            x, y, _, _ = obj.detection.bbox_xyxy
            label = f'#{obj.track_id} {obj.detection.class_name} {obj.detection.confidence:.2f}'
            cv2.putText(view, label, (max(0, int(x)), max(18, int(y) - 5)), cv2.FONT_HERSHEY_SIMPLEX, .43, outline, 1, cv2.LINE_AA)
            if target.valid:
                cv2.line(view, target.candidates['L'], target.candidates['R'], (160, 160, 160), 1)
                for name, point in target.candidates.items():
                    measurement = self.depth_estimates.get(obj.track_id, {}).get(name)
                    usable = measurement is None or measurement.surface_valid
                    marker_color = COLORS[name] if usable else (80, 80, 255)
                    cv2.drawMarker(view, point, marker_color, cv2.MARKER_CROSS if usable else cv2.MARKER_TILTED_CROSS,
                                   13 if active else 7, 2 if active else 1)
                    if active:
                        cv2.putText(view, name, (point[0] - 4, point[1] - 13), cv2.FONT_HERSHEY_SIMPLEX, .45, COLORS[name], 1, cv2.LINE_AA)
                        if name == self.selected:
                            cv2.circle(view, point, 11, COLORS[name], 2)
                        if measurement is not None and measurement.normal_valid:
                            try:
                                projected = self.frame.project(np.array([measurement.point_m,
                                    measurement.point_m + measurement.normal * .04]))
                                if np.all(np.isfinite(projected)) and np.max(np.abs(projected)) < 100000:
                                    start, end = np.rint(projected).astype(int)
                                    if np.linalg.norm(end - start) >= 3:
                                        cv2.arrowedLine(view, tuple(start), tuple(end), COLORS[name], 1, cv2.LINE_AA, tipLength=.25)
                            except (RuntimeError, ValueError, KeyError, cv2.error):
                                self.source_message = 'Normal vectors available; arrow projection is unsupported for this camera model.'
        canvas = np.full((max(780, self.view_height + 90), self.view_width + 590, 3), (24, 26, 31), np.uint8)
        canvas[:self.view_height, :self.view_width] = cv2.resize(view, (self.view_width, self.view_height))
        px, yy = self.view_width + 15, 30

        def line(text, color=(220, 225, 235), size=.46, gap=24):
            nonlocal yy
            cv2.putText(canvas, str(text), (px, yy), cv2.FONT_HERSHEY_SIMPLEX, size, color, 1, cv2.LINE_AA)
            yy += gap

        if self.experiment is not None:
            self.render_experiment_panel(line)
            for i, message in enumerate((self.message, self.source_message)):
                cv2.putText(canvas, message[:110], (12, self.view_height + 26 + 24 * i),
                            cv2.FONT_HERSHEY_SIMPLEX, .41, (220, 225, 235), 1, cv2.LINE_AA)
            self.render_projection_status(canvas)
            return canvas

        line('RGB-D AIM CANDIDATES' if has_depth(self.frame) else 'RGB ONLY / NO 3D DATA', (90, 200, 255), .65, 33)
        line('HELD IMAGE' if self.frozen else 'LIVE / ANALYZED RGB FRAMES', (90, 220, 150))
        line(f'Objects: {len(self.objects)}    Analysis: {self.analysis_ms:.0f} ms')
        line('Local model: ' + self.args.model.name, size=.40)
        if self.depth_view:
            line('Depth colors: 0.2-2.0 m; black = no depth', size=.40)
        line(f'Inside edge: {self.inset * 100:.1f}%   Row: {self.row_fraction * 100:.0f}%', gap=31)
        obj = next((obj for obj in self.objects if obj.track_id == self.selected_id), None)
        if obj is not None:
            line(f'Selected #{obj.track_id}: {obj.detection.class_name}', (90, 230, 130))
            if obj.track_id in self.body_regions:
                line('Aiming region: TUMBLER BODY', (90, 230, 130), .42)
            if self.target.valid:
                for name, (u, v) in self.target.candidates.items():
                    measurement = self.depth_estimates.get(obj.track_id, {}).get(name)
                    label = f'{name} ({u},{v})' + (' *' if name == self.selected else '')
                    if measurement is None:
                        line(label + ' | XYZ/n unavailable: RGB only', COLORS[name], .43, 24)
                        continue
                    flags = f'Depth {"YES" if measurement.depth_valid else "NO"} / Surface {"YES" if measurement.surface_valid else "NO"} / Normal {"YES" if measurement.normal_valid else "NO"}'
                    line(label + ' | ' + flags, COLORS[name], .40, 21)
                    xyz = '--' if measurement.point_m is None else ', '.join(f'{value:+.3f}' for value in measurement.point_m)
                    line('   XYZ m: ' + xyz, size=.43, gap=21)
                    normal = '--' if measurement.normal is None else ', '.join(f'{value:+.3f}' for value in measurement.normal)
                    line('   n: ' + normal + ' | ' + measurement.status, size=.40, gap=24)
                current = self.depth_estimates.get(obj.track_id, {}).get(self.selected)
                if current is not None and not current.normal_valid:
                    for chunk in textwrap.wrap(current.reason, 68)[:2]:
                        line(chunk, (100, 180, 245), .39, 18)
            else:
                line('No usable three-point row', (80, 150, 255))
                for chunk in textwrap.wrap(self.target.reason, 49)[:3]:
                    line(chunk, (190, 200, 210), .40, 20)
            if self.target.warnings:
                line(self.target.warnings[0][:54], (100, 170, 235), .38)
        else:
            line('NO VALID TARGET', (80, 150, 255))
            line('Place a clear object near the image center.', size=.41)
        yy = max(yy + 10, 460 if has_depth(self.frame) else 365)
        for text in ('Click object / TAB: select + hold', '1: LEFT   2: CENTER   3: RIGHT (+ hold)',
                     'E: start randomized manual comparison',
                     'SPACE: hold / resume live recognition', 'D: depth view   M: mask view   S: save',
                     'T: use tumbler body for selected object',
                     '[ / ]: edge inset    K / J: row up / down', 'Q / ESC: quit'):
            line(text, gap=21)
        yy += 10
        line('Green: body   Orange: excluded region', (150, 175, 205), .42, 22)
        line('XYZ: camera frame, metres; +X right +Y down +Z forward.', (150, 175, 205), .38, 20)
        line('n: local unit normal toward camera; no speaker angles.', (150, 175, 205), .38, 20)
        line('Depth validity is not guaranteed surface accuracy.', (150, 175, 205), .38, 20)
        for i, message in enumerate((self.message, self.source_message)):
            cv2.putText(canvas, message[:110], (12, self.view_height + 26 + 24 * i), cv2.FONT_HERSHEY_SIMPLEX, .41, (220, 225, 235), 1, cv2.LINE_AA)
        self.render_projection_status(canvas)
        return canvas

    def render_projection_status(self, canvas):
        if self.projection is None:
            return
        publisher = self.projection
        state = 'OFF / P to arm' if publisher.armed_id is None else f'ID {publisher.armed_id} / P to stop'
        reason = publisher.last_error or ((publisher.last_packet or {}).get('reason', 'starting'))
        text = f'PROJECTOR | {state} | {reason}'
        cv2.putText(canvas, text[:110], (12, self.view_height + 74),
                    cv2.FONT_HERSHEY_SIMPLEX, .41, (100, 220, 240), 1, cv2.LINE_AA)

    def save(self, allow_empty=False):
        if self.projection_mode:
            return self.save_projection_snapshot(allow_empty=allow_empty)
        valid = self.target is not None and self.target.valid
        if self.frame is None or (not valid and not allow_empty):
            self.message = 'No valid object and three candidates to save.'
            return None
        when = datetime.now().astimezone()
        folder = self.args.output / (when.strftime('%Y%m%d_%H%M%S_%f') + '_' + (self.selected if valid else 'no_target'))
        folder.mkdir(parents=True, exist_ok=False)
        h, w = self.frame.color_bgr.shape[:2]
        depth_available = has_depth(self.frame)
        selected_measurement = self.depth_estimates.get(self.selected_id, {}).get(self.selected)
        rgbd_files = save_rgbd(folder, self.frame) if depth_available else None
        record = {'schema_version': 5, 'saved_at': when.isoformat(),
                  'mode': 'automatic_rgbd_candidates' if depth_available else 'automatic_rgb_2d_candidates',
                  'depth_used': depth_available, 'coordinate_frame': 'rgb_image_pixels',
                  'coordinate_frame_3d': 'color camera optical: +X right, +Y down, +Z forward; metres' if depth_available else None,
                  'selected_measurement_3d': selected_measurement.to_dict() if selected_measurement else None,
                  'rgbd_files': rgbd_files,
                  'image_size': {'width': w, 'height': h}, 'camera': self.frame.metadata,
                  'selected_object_id': self.selected_id, 'selected_candidate': self.selected if valid else None,
                  'selected_pixel_uv': list(self.target.candidates[self.selected]) if valid else None,
                  'target': self.target.to_dict() if self.target else None,
                  'model': self.segmenter.model_info, 'inference_ms': self.segmenter.last_inference_ms,
                  'analysis_ms': self.analysis_ms,
                  'settings': {'row_fraction': self.row_fraction, 'edge_inset_fraction': self.inset,
                               'normal_radius_px': self.args.radius, 'depth_jump_mm': self.args.depth_jump_mm,
                               'max_residual_mm': self.args.max_residual_mm},
                  'trial_note': self.args.note, 'speaker_actuation': 'manual',
                  'segmentation': 'RGB instance segmentation + body geometry; same-frame depth validates candidate surfaces', 'objects': [],
                  'limitations': '3D measurements, when present, are in the color-camera frame. Fit quality is not surface accuracy. No speaker calibration, motor angles or acoustic optimum.'}
        for obj in self.objects:
            name, raw_name = f'mask_{obj.track_id}.png', f'model_mask_{obj.track_id}.png'
            object_name = f'object_mask_{obj.track_id}.png'
            body = self.body_regions.get(obj.track_id)
            body_name = f'body_mask_{obj.track_id}.png' if body is not None else None
            write_png(folder / name, self.targets[obj.track_id].mask)
            write_png(folder / raw_name, obj.detection.mask)
            write_png(folder / object_name, self.refined_masks[obj.track_id])
            if body_name:
                write_png(folder / body_name, self.aim_masks[obj.track_id])
            record['objects'].append({'id': obj.track_id, **obj.detection.to_dict(), 'target': self.targets[obj.track_id].to_dict(),
                                      'depth_used': depth_available, 'detection_depth_used': False,
                                      'refinement': self.refinement[obj.track_id],
                                      'body': body.to_dict() if body is not None else None,
                                      'body_mode_forced': obj.track_id in self.forced_body_ids,
                                      'measurements_3d': {key: value.to_dict() for key, value in self.depth_estimates.get(obj.track_id, {}).items()},
                                      'body_mask_file': body_name, 'object_mask_file': object_name,
                                      'mask_file': name, 'model_mask_file': raw_name})
        (folder / 'candidates.json').write_text(json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        write_png(folder / 'color.png', self.frame.color_bgr)
        write_png(folder / 'overlay.png', self.render())
        if valid:
            write_png(folder / 'mask.png', self.target.mask)
        self.message = 'Saved: ' + folder.name
        print(f'Saved automatic {"RGB-D" if depth_available else "RGB"} trial: {folder}', flush=True)
        return folder


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--demo', action='store_true', help='Real recognition and 3D measurements on the local saved RGB-D example')
    group.add_argument('--image', type=Path)
    group.add_argument('--replay', type=Path, help='Analyze a saved RGB-D capture folder or frame.npz')
    parser.add_argument('--rgb-only', action='store_true', help='Explicit color-only mode; no depth fallback is performed automatically')
    parser.add_argument('--model', type=Path, default=ROOT / 'models' / 'yolo11n-seg.pt')
    parser.add_argument('--confidence', type=float, default=.20)
    parser.add_argument('--imgsz', type=int, default=640)
    parser.add_argument('--device', default='cpu', help='Local model device, e.g. cpu')
    parser.add_argument('--classes', help='Optional comma-separated model class names')
    parser.add_argument('--no-refine', action='store_true', help='Diagnostic: use raw model masks without RGB hole refinement')
    parser.add_argument('--list-devices', action='store_true')
    parser.add_argument('--device-index', type=int, default=0)
    parser.add_argument('--width', type=int, default=640)
    parser.add_argument('--fps', type=int, default=30)
    parser.add_argument('--inset', type=float, default=.15)
    parser.add_argument('--row', type=float, default=.5)
    parser.add_argument('--radius', type=int, default=8, help='Normal estimation patch radius in RGB pixels')
    parser.add_argument('--depth-jump-mm', type=float, default=30.0)
    parser.add_argument('--max-residual-mm', type=float, default=5.0)
    parser.add_argument('--view-width', type=int, default=960)
    parser.add_argument('--output', type=Path, default=ROOT / 'auto_captures')
    parser.add_argument('--note', default='')
    parser.add_argument('--experiment-repeats', type=int, default=3, help='Randomized L/C/R blocks per manual experiment (1-30)')
    parser.add_argument('--experiment-seed', type=int, help='Optional reproducible randomization seed; normally generated per session')
    parser.add_argument('--project', '--td', dest='td', action='store_true', help='Enable local projector output; P arms the selected object')
    parser.add_argument('--projection-mode', action='store_true', help='Show object boundaries and temporary point preview')
    parser.add_argument('--surface-test', action='store_true', help='Show manual warp/ripple test guidance')
    parser.add_argument('--project-content-name', help='Display the selected media filename in projector guidance')
    parser.add_argument('--multi-object', action='store_true', help='Select up to eight objects for simultaneous projection')
    parser.add_argument('--media-library', type=Path, help='Local A-H media library shared with the projector')
    parser.add_argument('--project-region', choices=('object', 'aim'), help='Full object outline or legacy acoustic aiming region')
    parser.add_argument('--point-radius', type=int, default=8, help='Point preview radius in camera pixels')
    parser.add_argument('--margin-px', type=int, default=3, help='Point preview inset in camera pixels')
    parser.add_argument('--project-port', '--td-port', dest='td_port', type=int, default=7000, help='Local projector receiver port')
    parser.add_argument('--project-rate', '--td-rate', dest='td_rate', type=float, default=5., help='Contour heartbeat rate in Hz (0.5-30)')
    parser.add_argument('--stop-file', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--observe-dir', type=Path, help='Publish fresh raw camera images for the shared projection observer')
    parser.add_argument('--headless', action='store_true', help='Analyze and save one frame without a window')
    args = parser.parse_args(argv)
    if args.multi_object and not args.projection_mode:
        parser.error('--multi-object requires --projection-mode.')
    if args.observe_dir is not None and (args.demo or args.image or args.replay):
        parser.error('--observe-dir requires a live camera, not a saved image or replay.')
    if args.project_region is None:
        args.project_region = 'object' if args.projection_mode else 'aim'
    if not 1 <= args.point_radius <= 100 or not 0 <= args.margin_px <= 100:
        parser.error('Point radius must be 1-100 pixels and margin 0-100 pixels.')
    if not .05 <= args.inset <= .35 or not .1 <= args.row <= .9:
        parser.error('--inset must be 0.05-0.35 and --row 0.1-0.9')
    if args.width < 160 or args.fps < 1 or args.view_width < 320 or args.device_index < 0:
        parser.error('Invalid camera or display settings')
    if not 0 < args.confidence <= 1 or args.imgsz < 32 or args.imgsz % 32:
        parser.error('--confidence must be (0,1]; --imgsz must be a positive multiple of 32')
    if not 1 <= args.radius <= 40 or not np.isfinite(args.depth_jump_mm) or args.depth_jump_mm <= 0 or not np.isfinite(args.max_residual_mm) or args.max_residual_mm <= 0:
        parser.error('--radius must be 1-40; depth jump and residual must be finite positive millimetres')
    if not 1 <= args.experiment_repeats <= 30:
        parser.error('--experiment-repeats must be 1-30')
    if not 1 <= args.td_port <= 65535 or not np.isfinite(args.td_rate) or not .5 <= args.td_rate <= 30:
        parser.error('--project-port must be 1-65535; --project-rate must be 0.5-30')
    return args


def _read_live_frame(source, ui, observation, last_frame_at):
    """Refresh observation without changing a held image or its target identity."""
    if source is None or (ui.frozen and observation is None):
        return last_frame_at
    frame = source.read(timeout_ms=100)
    if frame is not None:
        if observation is not None:
            try:
                observation.publish(frame.color_bgr)
                observation_error = getattr(observation, 'last_error', '')
            except (OSError, ValueError, cv2.error) as exc:
                observation_error = str(exc)
            if isinstance(observation_error, str) and observation_error:
                warning_at = time.monotonic()
                previous_warning = getattr(ui, '_observation_warning_at', None)
                if previous_warning is None or warning_at - previous_warning >= 5:
                    print('Camera observation frame skipped; camera remains active: ' + observation_error,
                          file=sys.stderr, flush=True)
                    ui._observation_warning_at = warning_at
        if not ui.frozen:
            ui.analyze(frame)
        last_frame_at = time.monotonic()
        ui.source_message = ''
    elif not source.warming_up and time.monotonic() - last_frame_at > 2:
        ui.source_message = 'NO NEW FRAME - previous analyzed image and measurements only.'
    if time.monotonic() - last_frame_at > 12:
        raise RuntimeError('No complete input frames for 12 seconds. Check USB cable and other camera apps.')
    return last_frame_at


def main(argv=None):
    args = parse_args(argv)
    window_title = 'Gemini 2 | Object Boundary and Points' if args.projection_mode else WINDOW
    if args.projection_mode:
        from projection_display import enable_dpi_awareness
        enable_dpi_awareness()
    source, window_created, ui, observation = None, False, None, None
    try:
        if args.list_devices:
            print(json.dumps(list_devices(), ensure_ascii=False, indent=2))
            return 0
        print('Loading local automatic RGB segmentation model...', flush=True)
        segmenter = Segmenter(args.model, confidence=args.confidence, image_size=args.imgsz, class_names=args.classes, device=args.device)
        ui = AutoAimUI(args, segmenter)
        if args.td:
            ui.projection = ProjectionPublisher(port=args.td_port, rate_hz=args.td_rate)
            print('Projector link ready. Select an object, then P to start or stop projection.', flush=True)
        replay_path = ROOT / 'examples' / 'tumbler_rgbd' if args.demo else args.replay
        image_path = args.image
        if replay_path:
            frame = load_rgbd(replay_path)
            if args.rgb_only:
                frame = RGBFrame(frame.color_bgr, {**frame.metadata, 'source': 'rgb_only_replay', 'depth_used': False})
            ui.analyze(frame)
            ui.static = ui.frozen = True
        elif image_path:
            if not image_path.is_file():
                raise ValueError(f'RGB image missing: {image_path}. Use --image with your saved RGB image.')
            color = cv2.imdecode(np.fromfile(image_path, np.uint8), cv2.IMREAD_COLOR)
            if color is None:
                raise ValueError(f'Could not decode {image_path}')
            ui.analyze(RGBFrame(color, {'source': 'saved_rgb_image', 'path': str(image_path), 'depth_used': False}))
            ui.static = ui.frozen = True
        else:
            source_type = RGBSource if args.rgb_only else CameraSource
            source = source_type(device_index=args.device_index, width=args.width, fps=args.fps)
            source.start()
            if args.observe_dir is not None:
                observation = CameraObservationWriter(
                    args.observe_dir, session_id=ui.projection.session_id if ui.projection is not None else None)
            print('Gemini 2 COLOR only.' if args.rgb_only else 'Gemini 2 RGB + DEPTH, synchronized and aligned to COLOR.', flush=True)
        last_frame_at = time.monotonic()
        while True:
            if args.stop_file is not None and args.stop_file.exists():
                break
            last_frame_at = _read_live_frame(source, ui, observation, last_frame_at)
            if ui.projection is not None:
                ui.projection.publish(ui, source_stale=(source is not None and not ui.frozen
                                                       and time.monotonic() - last_frame_at > 2))
            if ui.frame is None:
                continue
            if args.headless:
                saved = ui.save(allow_empty=True)
                if args.projection_mode:
                    print(json.dumps({'capture': str(saved), 'objects': len(ui.objects),
                                      'selected_id': ui.selected_id, 'selected_ids': sorted(ui.selected_ids),
                                      'outline_ready': ui.selection_ready,
                                      'physical_alignment_verified': False}, ensure_ascii=False))
                    return 0 if ui.selection_ready else 2
                print(json.dumps({'capture': str(saved), 'objects': len(ui.objects), 'selected_id': ui.selected_id,
                                  'target': ui.target.to_dict() if ui.target else None,
                                  'depth_used': has_depth(ui.frame),
                                  'measurements_3d': {key: {field: value.to_dict()[field] for field in (
                                      'pixel', 'point_m', 'normal', 'depth_valid', 'surface_valid', 'normal_valid', 'status')}
                                      for key, value in ui.depth_estimates.get(ui.selected_id, {}).items()}}, ensure_ascii=False))
                return 0 if ui.target is not None and ui.target.valid else 2
            if not window_created:
                cv2.namedWindow(window_title, cv2.WINDOW_AUTOSIZE)
                cv2.setMouseCallback(window_title, ui.mouse)
                if args.projection_mode:
                    cv2.moveWindow(window_title, 20, 40)
                window_created = True
            cv2.imshow(window_title, ui.render())
            key = cv2.waitKey(20) & 0xFF
            if ui.pending_key is not None:
                if key not in (27, ord('q'), ord('Q')):
                    key = ui.pending_key
                ui.pending_key = None
            if key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(window_title, cv2.WND_PROP_VISIBLE) < 1:
                break
            try:
                if ui.handle_key(key) == 'resumed':
                    last_frame_at = time.monotonic()
            except (ValueError, RuntimeError, OSError, cv2.error) as exc:
                ui.message = f'Action failed: {exc}'
                print(ui.message, file=sys.stderr)
        return 0
    except (ValueError, RuntimeError, OSError, ImportError, cv2.error) as exc:
        print(f'Automatic RGB-D error: {exc}', file=sys.stderr)
        print('Run setup.ps1 if the local model is missing. See README.md.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if ui is not None:
            if ui.projection is not None:
                ui.projection.close(ui)
            try:
                ui.close_experiment()
            except (ValueError, RuntimeError, OSError) as exc:
                print(f'Could not mark experiment interrupted: {exc}. Earlier confirmed trials remain on disk.', file=sys.stderr)
        if observation is not None:
            try:
                observation.close()
            except OSError as exc:
                print(f'Could not close camera observation: {exc}', file=sys.stderr)
        if source is not None:
            source.close()
        if window_created:
            cv2.destroyAllWindows()


if __name__ == '__main__':
    raise SystemExit(main())

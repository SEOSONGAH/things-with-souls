"""RGB-only object outline and three aiming candidates for manual speaker trials."""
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

from rgb_camera import RGBFrame, RGBSource, list_devices
from rgb_target import GrabCutSession

WINDOW = 'Gemini 2 | RGB Aim Candidates'
ROOT = Path(__file__).resolve().parent
COLORS = {'L': (255, 170, 70), 'C': (40, 235, 255), 'R': (220, 110, 245)}


def write_png(path, image):
    ok, encoded = cv2.imencode('.png', image)
    if not ok:
        raise OSError(f'Could not encode {path}')
    encoded.tofile(str(path))


class RGBProbeUI:
    def __init__(self, args):
        self.args = args
        self.frame = None
        self.frozen = False
        self.static = False
        self.session = None
        self.result = None
        self.selected = 'C'
        self.mode = 'box'
        self.drag_start = None
        self.drag_current = None
        self.stroke_previous = None
        self.foreground_marks = None
        self.background_marks = None
        self.dirty = False
        self.show_mask = False
        self.inset = args.inset
        self.row_fraction = args.row
        self.brush_radius = 4
        self.display_scale = 1.0
        self.view_width = self.view_height = 0
        self.message = 'Drag a rectangle around ONE object; leave some background around it.'
        self.source_message = ''

    def set_frame(self, frame):
        self.frame = frame

    def clear_target(self):
        self.session = self.result = None
        self.foreground_marks = self.background_marks = None
        self.dirty = False
        self.mode = 'box'
        self.drag_start = self.drag_current = self.stroke_previous = None

    def resume(self):
        if self.static:
            self.message = 'Still image: press R and drag to select another object.'
            return
        self.clear_target()
        self.frozen = False
        self.message = 'LIVE. Drag a box to freeze and extract the object outline.'

    def select_rect(self, rect):
        if self.frame is None:
            return
        self.frozen = True
        self.session = GrabCutSession(self.frame.color_bgr.copy(), tuple(rect))
        self.foreground_marks = np.zeros(self.frame.color_bgr.shape[:2], np.uint8)
        self.background_marks = self.foreground_marks.copy()
        self.dirty = False
        self.refine()
        self.mode = 'pick'

    def refine(self):
        if self.session is None:
            self.message = 'First press R and drag a rectangle around the object.'
            return
        self.result = self.session.refine(row_fraction=self.row_fraction, edge_inset=self.inset)
        self.dirty = False
        self.message = ('Check the outline. 1/2/3 selects L/C/R; F/B paints corrections.'
                        if self.result.valid else self.result.reason)

    def update_candidates(self):
        if self.session is not None and not self.dirty:
            self.result = self.session.result(row_fraction=self.row_fraction, edge_inset=self.inset)

    def pixel_from_display(self, x, y):
        if self.frame is None or not (0 <= x < self.view_width and 0 <= y < self.view_height):
            return None
        h, w = self.frame.color_bgr.shape[:2]
        return min(w - 1, int(x / self.display_scale)), min(h - 1, int(y / self.display_scale))

    def paint(self, start, end):
        foreground = self.mode == 'fg'
        old_foreground = self.session.foreground_mask.copy()
        old_background = self.session.background_mask.copy()
        self.session.mark_stroke([start, end], foreground=foreground, radius=self.brush_radius)
        self.foreground_marks = self.session.foreground_mask.copy()
        self.background_marks = self.session.background_mask.copy()
        if (np.array_equal(old_foreground, self.foreground_marks)
                and np.array_equal(old_background, self.background_marks)):
            if not self.dirty:
                self.message = 'No new correction applied. Paint inside the object selection rectangle.'
            return
        self.dirty = True
        self.message = 'Corrections pending. Press ENTER to update outline and candidates.'

    def mouse(self, event, x, y, flags, param):
        pixel = self.pixel_from_display(x, y)
        if event == cv2.EVENT_LBUTTONDOWN and pixel is not None:
            if self.mode == 'box':
                self.frozen = True
                self.clear_target()
                self.drag_start = self.drag_current = pixel
            elif self.mode in ('fg', 'bg') and self.session is not None:
                self.stroke_previous = pixel
                self.paint(pixel, pixel)
            elif self.result is not None and self.result.valid and not self.dirty:
                name, point = min(self.result.candidates.items(), key=lambda kv: np.linalg.norm(np.subtract(kv[1], pixel)))
                if np.linalg.norm(np.subtract(point, pixel)) <= 22:
                    self.selected = name
                    self.message = f'Selected {name}. Aim by hand, then S saves this candidate.'
        elif event == cv2.EVENT_MOUSEMOVE and pixel is not None:
            if self.drag_start is not None:
                self.drag_current = pixel
            elif self.stroke_previous is not None:
                self.paint(self.stroke_previous, pixel)
                self.stroke_previous = pixel
        elif event == cv2.EVENT_LBUTTONUP:
            self.stroke_previous = None
            if self.drag_start is not None:
                end = pixel if pixel is not None else self.drag_current
                start = self.drag_start
                self.drag_start = self.drag_current = None
                x0, x1 = sorted((start[0], end[0]))
                y0, y1 = sorted((start[1], end[1]))
                if x1 - x0 < 12 or y1 - y0 < 12:
                    self.message = 'Box too small. Drag around the complete object.'
                else:
                    try:
                        self.select_rect((x0, y0, x1 - x0 + 1, y1 - y0 + 1))
                    except (ValueError, RuntimeError, cv2.error) as exc:
                        self.result = None
                        self.message = f'Outline failed: {exc}'

    def render(self):
        assert self.frame is not None
        h, w = self.frame.color_bgr.shape[:2]
        self.display_scale = min(1.0, self.args.view_width / w)
        self.view_width, self.view_height = round(w * self.display_scale), round(h * self.display_scale)
        view = self.frame.color_bgr.copy()
        if self.result is not None:
            mask = self.result.mask != 0
            if self.show_mask:
                view = np.repeat((mask * 210).astype(np.uint8)[..., None], 3, axis=2)
            else:
                tint = np.full_like(view, (100, 200, 110))
                view[mask] = cv2.addWeighted(view, 0.85, tint, 0.15, 0)[mask]
            cv2.drawContours(view, self.result.contours, -1, (80, 230, 110), 1)
            cv2.drawContours(view, self.result.holes, -1, (60, 120, 240), 1)
        if self.foreground_marks is not None and self.dirty:
            view[self.foreground_marks != 0] = (70, 245, 90)
            view[self.background_marks != 0] = (70, 70, 245)
        if self.drag_start is not None:
            cv2.rectangle(view, self.drag_start, self.drag_current, (255, 220, 80), 1)
        if self.result is not None and self.result.valid and not self.dirty:
            p_left, p_right = self.result.candidates['L'], self.result.candidates['R']
            cv2.line(view, p_left, p_right, (180, 180, 180), 1)
            for name, point in self.result.candidates.items():
                point = tuple(map(int, point))
                color = COLORS[name]
                cv2.drawMarker(view, point, color, cv2.MARKER_CROSS, 14, 2)
                if name == self.selected:
                    cv2.circle(view, point, 12, color, 2)
                cv2.putText(view, name, (point[0] - 5, point[1] - 16),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2, cv2.LINE_AA)
        view = cv2.resize(view, (self.view_width, self.view_height))
        panel_width = 445
        canvas = np.full((max(660, self.view_height + 82), self.view_width + panel_width, 3), (24, 26, 31), np.uint8)
        canvas[:self.view_height, :self.view_width] = view
        px, yy = self.view_width + 17, 30

        def line(text, color=(220, 225, 235), size=0.47, gap=25):
            nonlocal yy
            cv2.putText(canvas, str(text), (px, yy), cv2.FONT_HERSHEY_SIMPLEX, size, color, 1, cv2.LINE_AA)
            yy += gap

        source = self.frame.metadata.get('source', '')
        line('RGB AIM CANDIDATES', (90, 200, 255), 0.66, 34)
        line('SYNTHETIC RGB DEMO' if source == 'synthetic_rgb_demo' else ('SAVED RGB IMAGE' if self.static else 'GEMINI 2 / COLOR STREAM ONLY'), gap=27)
        line('FROZEN - manual speaker comparison' if self.frozen else 'LIVE - drag around one object', (90, 220, 150), gap=29)
        line(f'Tool: {self.mode.upper()}     Selected: {self.selected}')
        line(f'Inside edge: {self.inset * 100:.0f}% of body row width')
        line(f'Target row: {self.row_fraction * 100:.0f}% of object height', gap=31)
        if self.dirty:
            line('MASK EDITED - press ENTER to recalculate', (80, 160, 255))
        elif self.result is not None:
            line('3 CANDIDATES READY' if self.result.valid else 'NO RELIABLE 3-POINT ROW',
                 (90, 230, 130) if self.result.valid else (80, 150, 255))
            if self.result.valid:
                for name in ('L', 'C', 'R'):
                    u, v = self.result.candidates[name]
                    line(f'{name}: pixel ({u}, {v})', COLORS[name])
            for chunk in textwrap.wrap(self.result.reason, 49)[:3]:
                line(chunk, (175, 195, 215), 0.42, 20)
            for warning in self.result.warnings[:1]:
                for chunk in textwrap.wrap(warning, 49)[:2]:
                    line(chunk, (90, 180, 235), 0.40, 19)
        else:
            line('1. Drag a box around one complete object.')
            line('2. Check / correct the extracted outline.')
            line('3. Select L/C/R and compare by hand.')
        yy = max(yy + 18, 385)
        line('R: rectangle     V: select candidate', gap=23)
        line('F: foreground brush   B: background brush', gap=23)
        line('ENTER: apply corrections   M: mask view', gap=23)
        line('1: LEFT   2: CENTER   3: RIGHT', gap=23)
        line('[ / ]: edge inset    K / J: row up / down', gap=23)
        line('S: save selected trial   SPACE: live / hold', gap=23)
        line('X: clear     Q / ESC: quit', gap=30)
        line('RGB pixel candidates; no depth or 3D normals.', (150, 175, 205), 0.42, 22)
        line('Check outline and camera/speaker alignment.', (150, 175, 205), 0.42, 22)
        line('Points do not show the actual sound beam size.', (150, 175, 205), 0.42, 22)
        for i, text in enumerate((self.message, self.source_message)):
            cv2.putText(canvas, text[:105], (12, self.view_height + 26 + 24 * i),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.42, (220, 225, 235), 1, cv2.LINE_AA)
        return canvas

    def save(self):
        if self.result is None or not self.result.valid or self.dirty:
            self.message = 'A valid, updated outline and three candidates are required before saving.'
            return None
        when = datetime.now().astimezone()
        target = self.args.output / (when.strftime('%Y%m%d_%H%M%S_%f') + '_' + self.selected)
        target.mkdir(parents=True, exist_ok=False)
        h, w = self.frame.color_bgr.shape[:2]
        record = {'schema_version': 2, 'saved_at': when.isoformat(), 'mode': 'rgb_2d_candidates',
                  'depth_used': False, 'coordinate_frame': 'rgb_image_pixels',
                  'image_size': {'width': w, 'height': h}, 'selected_candidate': self.selected,
                  'selected_pixel_uv': list(map(int, self.result.candidates[self.selected])),
                  'candidates_normalized_uv': {k: [float(p[0] / max(w - 1, 1)), float(p[1] / max(h - 1, 1))]
                                               for k, p in self.result.candidates.items()},
                  'target': self.result.to_dict(), 'camera': self.frame.metadata,
                  'settings': {'row_fraction': self.row_fraction, 'edge_inset_fraction': self.inset},
                  'trial_note': self.args.note, 'speaker_actuation': 'manual',
                  'segmentation': 'user ROI + RGB GrabCut with optional user brush correction',
                  'limitations': 'Uncalibrated 2D candidate pixels; not acoustic optima, angles, or beam footprint.'}
        (target / 'candidates.json').write_text(json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
        write_png(target / 'color.png', self.frame.color_bgr)
        write_png(target / 'mask.png', self.result.mask)
        write_png(target / 'overlay.png', self.render())
        write_png(target / 'foreground_marks.png', self.foreground_marks)
        write_png(target / 'background_marks.png', self.background_marks)
        self.message = f'Saved candidate {self.selected}: {target.name}'
        print(f'Saved RGB trial: {target}', flush=True)
        return target

    def handle_key(self, key):
        if key == 32:
            if self.frozen:
                self.resume()
                return 'resumed'
            self.frozen = True
            self.message = 'Snapshot held. R then drag around the object.'
        elif key in (ord('s'), ord('S')):
            self.save()
        elif key in (ord('1'), ord('2'), ord('3')):
            self.selected = {'1': 'L', '2': 'C', '3': 'R'}[chr(key)]
        elif key in (ord('r'), ord('R')):
            self.mode = 'box'
        elif key in (ord('v'), ord('V')):
            self.mode = 'pick'
        elif key in (ord('f'), ord('F'), ord('b'), ord('B')):
            if self.session is not None:
                self.mode = 'fg' if chr(key).lower() == 'f' else 'bg'
            else:
                self.message = 'Draw an object rectangle before using the correction brushes.'
        elif key in (10, 13):
            self.refine()
        elif key in (ord('m'), ord('M')):
            self.show_mask = not self.show_mask
        elif key in (ord('x'), ord('X')):
            self.clear_target()
        elif key in (ord('['), ord(']')):
            self.inset = round(float(np.clip(self.inset + (0.025 if key == ord(']') else -0.025), 0.05, 0.35)), 3)
            self.update_candidates()
        elif key in (ord('j'), ord('J'), ord('k'), ord('K')):
            self.row_fraction = round(float(np.clip(self.row_fraction + (0.05 if chr(key).lower() == 'j' else -0.05), 0.1, 0.9)), 3)
            self.update_candidates()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--demo', action='store_true')
    group.add_argument('--image', type=Path, help='Analyze a saved RGB image without a camera')
    parser.add_argument('--list-devices', action='store_true')
    parser.add_argument('--device-index', type=int, default=0)
    parser.add_argument('--width', type=int, default=640)
    parser.add_argument('--fps', type=int, default=30)
    parser.add_argument('--roi', type=int, nargs=4, metavar=('X', 'Y', 'W', 'H'))
    parser.add_argument('--inset', type=float, default=0.15)
    parser.add_argument('--row', type=float, default=0.5)
    parser.add_argument('--view-width', type=int, default=960)
    parser.add_argument('--output', type=Path, default=ROOT / 'rgb_captures')
    parser.add_argument('--note', default='')
    parser.add_argument('--headless', action='store_true')
    args = parser.parse_args(argv)
    if not 0.05 <= args.inset <= 0.35 or not 0.1 <= args.row <= 0.9:
        parser.error('--inset must be 0.05-0.35 and --row 0.1-0.9')
    if args.width < 160 or args.fps < 1 or args.view_width < 320 or args.device_index < 0:
        parser.error('Invalid camera or display settings')
    if args.headless and not args.demo and args.roi is None and not args.list_devices:
        parser.error('--headless requires --roi X Y W H (except synthetic demo)')
    return args


def main(argv=None):
    args = parse_args(argv)
    ui = RGBProbeUI(args)
    source = None
    window_created = False
    pending_roi = tuple(args.roi) if args.roi else None
    try:
        if args.list_devices:
            devices = list_devices()
            print(json.dumps(devices, ensure_ascii=False, indent=2))
            if not devices:
                print('No Gemini 2 detected. Check USB connection and close other camera apps.')
            return 0
        if args.demo:
            from rgb_demo import make_rgb_demo
            frame, demo_roi = make_rgb_demo()
            ui.set_frame(frame)
            ui.static = ui.frozen = True
            pending_roi = pending_roi or demo_roi
        elif args.image:
            image = cv2.imdecode(np.fromfile(args.image, np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError(f'Could not decode {args.image}')
            ui.set_frame(RGBFrame(image, {'source': 'saved_rgb_image', 'path': str(args.image), 'depth_used': False}))
            ui.static = ui.frozen = True
        else:
            source = RGBSource(device_index=args.device_index, width=args.width, fps=args.fps)
            source.start()
            print('Gemini 2 RGB-only stream opened. Depth and IR streams are not enabled.', flush=True)
        last_frame_at = time.monotonic()
        while True:
            if source is not None and not ui.frozen:
                frame = source.read(timeout_ms=100)
                if frame is not None:
                    ui.set_frame(frame)
                    last_frame_at = time.monotonic()
                    ui.source_message = ''
                elif not source.warming_up and time.monotonic() - last_frame_at > 2:
                    ui.source_message = 'NO NEW FRAME - last image only; check the camera connection.'
                if time.monotonic() - last_frame_at > 12:
                    raise RuntimeError('No usable RGB frames for 12 seconds. Check cable and other camera applications.')
            if ui.frame is None:
                continue
            if pending_roi is not None:
                ui.select_rect(pending_roi)
                pending_roi = None
            if args.headless:
                saved = ui.save()
                print(json.dumps(ui.result.to_dict(), ensure_ascii=False, indent=2, allow_nan=False))
                return 0 if saved else 2
            if not window_created:
                cv2.namedWindow(WINDOW, cv2.WINDOW_AUTOSIZE)
                cv2.setMouseCallback(WINDOW, ui.mouse)
                window_created = True
            cv2.imshow(WINDOW, ui.render())
            key = cv2.waitKey(25) & 0xFF
            if key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
            try:
                if ui.handle_key(key) == 'resumed':
                    last_frame_at = time.monotonic()
            except (ValueError, RuntimeError, OSError, cv2.error) as exc:
                ui.message = f'Action failed: {exc}'
                print(ui.message, file=sys.stderr)
        return 0
    except (ValueError, RuntimeError, OSError, ImportError, cv2.error) as exc:
        print(f'RGB candidate error: {exc}', file=sys.stderr)
        print('See README.md. Camera-free check: python app.py --demo', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if source is not None:
            source.close()
        if window_created:
            cv2.destroyAllWindows()


if __name__ == '__main__':
    raise SystemExit(main())

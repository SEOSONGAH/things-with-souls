"""Direct projector-coordinate test pointer, independent of camera calibration."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from projection_display import choose_display, enable_dpi_awareness, list_displays
from projection_preview import open_output_window

CONTROL = 'Gemini | Projector Pointer Control'
OUTPUT = 'Gemini | Direct Projector Pointer'


def pointer_image(width, height, uv=(.5, .5), radius=12, visible=True):
    if width < 2 or height < 2 or not 2 <= radius <= 80:
        raise ValueError('Invalid pointer image size or radius.')
    position = np.asarray(uv, dtype=float)
    if position.shape != (2,) or not np.isfinite(position).all() or np.any(position < 0) or np.any(position > 1):
        raise ValueError('Pointer coordinates must be finite normalized pairs within 0..1.')
    image = np.zeros((height, width, 3), np.uint8)
    if visible:
        x, y = np.rint(position * [width - 1, height - 1]).astype(int)
        cv2.circle(image, (x, y), radius, (30, 30, 255), -1, cv2.LINE_AA)
        cv2.circle(image, (x, y), radius + 5, (255, 255, 255), 2, cv2.LINE_AA)
        cv2.drawMarker(image, (x, y), (255, 255, 255), cv2.MARKER_CROSS,
                       radius * 2 + 27, 1, cv2.LINE_AA)
    return image


def preview_to_uv(x, y, width=640, height=360):
    if not (0 <= x < width and 0 <= y < height):
        return None
    return [x / (width - 1), y / (height - 1)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--display', type=int)
    parser.add_argument('--u', type=float, default=.5)
    parser.add_argument('--v', type=float, default=.5)
    parser.add_argument('--radius', type=int, default=12)
    parser.add_argument('--ready-file', type=Path)
    parser.add_argument('--stop-file', type=Path)
    args = parser.parse_args(argv)
    enable_dpi_awareness()
    display = choose_display(args.display)
    pointer_image(2, 2, (args.u, args.v), args.radius)  # Validate before opening a window.
    preview_w = 640
    preview_h = max(2, round(preview_w * display.height / display.width))
    state = {'uv': [args.u, args.v], 'visible': True, 'radius': args.radius}
    output_open = control_open = False
    dirty, previous = True, None

    def mouse(event, x, y, flags, _):
        if event == cv2.EVENT_LBUTTONDOWN or (event == cv2.EVENT_MOUSEMOVE and flags & cv2.EVENT_FLAG_LBUTTON):
            position = preview_to_uv(x, y, preview_w, preview_h)
            if position is not None:
                state['uv'] = position
                state['visible'] = True

    try:
        rect = open_output_window(OUTPUT, SimpleNamespace(width=display.width,
                                  height=display.height, fullscreen=True), display)
        output_open = True
        cv2.namedWindow(CONTROL, cv2.WINDOW_AUTOSIZE)
        control_open = True
        primary = next((item for item in list_displays() if item.primary), None)
        if primary is not None:
            cv2.moveWindow(CONTROL, primary.x + 50, primary.y + 60)
        cv2.setMouseCallback(CONTROL, mouse)
        print(f'Direct pointer on display {display.index}: {display.width}x{display.height}. '
              'Click/drag the control preview. Q/Esc closes both windows.', flush=True)
        while args.stop_file is None or not args.stop_file.exists():
            current = (tuple(state['uv']), state['visible'], state['radius'])
            dirty = current != previous
            if dirty:
                image = pointer_image(display.width, display.height, state['uv'], state['radius'], state['visible'])
                control = np.full((preview_h + 100, preview_w, 3), (28, 28, 28), np.uint8)
                control[:preview_h] = cv2.resize(image, (preview_w, preview_h), interpolation=cv2.INTER_AREA)
                instructions = ('CLICK / DRAG: move pointer | arrows / WASD: fine move',
                                'C: center | SPACE: hide/show | +/-: size | Q/ESC: close',
                                'Direct screen coordinates. Not calibrated to an object.')
                for index, line in enumerate(instructions):
                    cv2.putText(control, line, (12, preview_h + 25 + 26 * index),
                                cv2.FONT_HERSHEY_SIMPLEX, .43, (230, 230, 230), 1, cv2.LINE_AA)
                cv2.imshow(OUTPUT, image)
                cv2.imshow(CONTROL, control)
                if args.ready_file:
                    args.ready_file.parent.mkdir(parents=True, exist_ok=True)
                    data = {'mode': 'direct_pointer', 'display': asdict(display),
                            'window_rect': rect, 'pointer_uv': state['uv'],
                            'pointer_pixel': np.rint(np.array(state['uv']) * [display.width - 1, display.height - 1]).astype(int).tolist(),
                            'visible': state['visible'], 'radius': state['radius'], 'object_calibrated': False}
                    temporary = args.ready_file.with_suffix('.tmp')
                    temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
                    temporary.replace(args.ready_file)
                previous = current
            key = cv2.waitKeyEx(20)
            if key in (27, ord('q'), ord('Q')):
                break
            try:
                if any(cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1 for title in (CONTROL, OUTPUT)):
                    break
            except cv2.error:
                break  # A window may already have been destroyed by its close button.
            movement = {2424832: (-1, 0), 2555904: (1, 0), 2490368: (0, -1), 2621440: (0, 1),
                        ord('a'): (-1, 0), ord('d'): (1, 0), ord('w'): (0, -1), ord('s'): (0, 1)}
            if key in movement:
                dx, dy = movement[key]
                state['uv'] = np.clip(np.asarray(state['uv']) + [dx * 5 / (display.width - 1),
                                          dy * 5 / (display.height - 1)], 0, 1).tolist()
            elif key in (ord('c'), ord('C')):
                state['uv'] = [.5, .5]
            elif key == 32:
                state['visible'] = not state['visible']
            elif key in (ord('+'), ord('='), ord('-')):
                state['radius'] = int(np.clip(state['radius'] + (-2 if key == ord('-') else 2), 2, 80))
        return 0
    finally:
        for title, opened in ((CONTROL, control_open), (OUTPUT, output_open)):
            if opened:
                try:
                    cv2.destroyWindow(title)
                except cv2.error:
                    pass


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, cv2.error) as exc:
        print(f'Projector pointer failed: {exc}', flush=True)
        raise SystemExit(1)

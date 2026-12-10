"""Receive local object contours and render directly to a projector.

Use --pattern for four-point calibration, then --projector --calibration FILE
for mapped object output. Physical alignment still needs checking on the surface.
"""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import socket
import time

import cv2
import numpy as np

from projection_display import choose_display, enable_dpi_awareness, list_displays
from projection_library import MultiContentManager, load_media_library
from projection_render import (PacketState, render_frame, load_calibration, MAX_PACKET_BYTES,
                               DEFAULT_MARKER_BOX, marker_points_from_box, packet_targets)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=7000)
    parser.add_argument('--width', type=int, help='Output width; fullscreen defaults to the display native width')
    parser.add_argument('--height', type=int, help='Output height; fullscreen defaults to the display native height')
    parser.add_argument('--calibration', type=Path)
    parser.add_argument('--projector', action='store_true', help='Require a matching planar calibration instead of camera-space preview')
    parser.add_argument('--pattern', action='store_true', help='Show four calibration markers')
    parser.add_argument('--blank', action='store_true', help='Keep the projector black; ignore targets and pattern keys')
    parser.add_argument('--effect', choices=('points', 'bands', 'media', 'grid', 'ripple'), default='points',
                        help='Content inside the selected object; temporary points by default')
    parser.add_argument('--surface-controls', action='store_true',
                        help='Open manual surface warp and radial effect controls on the primary monitor')
    parser.add_argument('--media', type=Path, help='Local image or silent looping video for --effect media')
    parser.add_argument('--media-library', type=Path,
                        help='Local version-1 JSON mapping A-H content IDs to local media files')
    parser.add_argument('--point-radius', type=int, default=8, help='Temporary point radius in projector pixels')
    parser.add_argument('--margin-px', type=int, default=3, help='Inset from object boundary in projector pixels')
    parser.add_argument('--marker-box', type=float, nargs=4, default=list(DEFAULT_MARKER_BOX),
                        metavar=('LEFT', 'TOP', 'RIGHT', 'BOTTOM'),
                        help='Normalized marker rectangle; use identical values in the calibration program')
    parser.add_argument('--fullscreen', action='store_true', help='Borderless native-size output on an extended secondary display')
    parser.add_argument('--display', type=int, help='1-based display index from --list-displays')
    parser.add_argument('--list-displays', action='store_true')
    parser.add_argument('--clean', action='store_true', help='Hide text overlay in windowed preview')
    parser.add_argument('--diagnostics', action='store_true', help='Show diagnostic text even in fullscreen output')
    parser.add_argument('--ready-file', type=Path, help='Write startup status after the output window is ready')
    parser.add_argument('--stop-file', type=Path, help='Exit cleanly when this file appears')
    parser.add_argument('--headless', action='store_true')
    parser.add_argument('--frames', type=int, default=1, help='Number of accepted packets before headless save')
    parser.add_argument('--output', type=Path, default=Path(__file__).parent / 'auto_validation' / 'projection_preview.png')
    parser.add_argument('--timeout', type=float, default=15., help='Headless receive deadline in seconds')
    parser.add_argument('--stale-after', type=float, default=2.)
    args = parser.parse_args(argv)
    if (not 1 <= args.port <= 65535
            or any(size is not None and not 2 <= size <= 8192 for size in (args.width, args.height))):
        parser.error('Invalid UDP port or image dimensions.')
    if args.frames < 1 or not np.isfinite(args.timeout) or args.timeout <= 0 or not np.isfinite(args.stale_after) or args.stale_after <= 0:
        parser.error('Frames and timeout values must be positive.')
    if args.display is not None and args.display < 1:
        parser.error('Display indices start at 1. Use --list-displays.')
    if args.clean and args.diagnostics:
        parser.error('Choose either --clean or --diagnostics.')
    if args.blank and (args.pattern or args.projector or args.calibration is not None):
        parser.error('--blank cannot be combined with pattern or calibrated output.')
    if not 1 <= args.point_radius <= 64 or not 0 <= args.margin_px <= 100:
        parser.error('--point-radius must be 1-64; --margin-px must be 0-100.')
    if args.media is not None and args.effect != 'media':
        parser.error('Use --effect media with --media FILE.')
    if args.effect == 'media' and args.media is None and args.media_library is None:
        parser.error('--effect media requires --media FILE or --media-library FILE.')
    if args.headless and (args.fullscreen or args.display is not None):
        parser.error('Headless rendering cannot select a display or open fullscreen.')
    if args.surface_controls and (args.headless or args.blank or args.pattern or args.diagnostics):
        parser.error('--surface-controls cannot use headless, blank, pattern or diagnostics modes.')
    try:
        marker_points_from_box(args.marker_box)
    except ValueError as exc:
        parser.error(str(exc))
    return args


def prepare_output(args):
    """Resolve native output geometry and reject unsafe/unusable projection modes."""
    if args.fullscreen and not (args.projector or args.pattern or args.blank):
        raise ValueError('Fullscreen output requires --blank, --pattern or calibrated --projector mode.')
    if args.projector and not args.pattern and args.calibration is None:
        raise ValueError('Projector output requires --calibration. Run four-point calibration first.')
    display = choose_display(args.display) if args.fullscreen or args.display is not None else None
    if args.fullscreen:
        for requested, native in ((args.width, display.width), (args.height, display.height)):
            if requested is not None and requested != native:
                raise ValueError('Fullscreen dimensions must match the native display resolution; omit --width/--height to use it.')
        args.width, args.height = display.width, display.height
    else:
        args.width = 1280 if args.width is None else args.width
        args.height = 720 if args.height is None else args.height
    if not 2 <= args.width <= 8192 or not 2 <= args.height <= 8192:
        raise ValueError('Output dimensions must be between 2 and 8192 pixels.')
    calibration = (load_calibration(args.calibration, projector_size=[args.width, args.height])
                   if args.calibration else None)
    return display, calibration


def open_output_window(title, args, display):
    """Place a black window on the destination before switching to fullscreen."""
    enable_dpi_awareness()
    cv2.namedWindow(title, cv2.WINDOW_NORMAL)
    try:
        cv2.resizeWindow(title, args.width, args.height)
        if display is not None:
            cv2.moveWindow(title, display.x, display.y)
        black = np.zeros((args.height, args.width, 3), np.uint8)
        cv2.imshow(title, black)
        cv2.waitKey(1)
        if args.fullscreen:
            cv2.setWindowProperty(title, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN)
            deadline = time.monotonic() + 3.
            expected = (display.x, display.y, display.width, display.height)
            while True:
                cv2.imshow(title, black)
                key = cv2.waitKey(20) & 255
                if key in (27, ord('q'), ord('Q')):
                    raise ValueError('Output startup cancelled.')
                rect = tuple(cv2.getWindowImageRect(title))
                if rect == expected:
                    break
                if time.monotonic() >= deadline:
                    raise ValueError(f'Fullscreen output rectangle {rect} does not match display {expected}.')
        return tuple(cv2.getWindowImageRect(title))
    except Exception:
        cv2.destroyWindow(title)
        raise


def write_ready_file(path, args, display, window_rect, library=None):
    if path is None:
        return
    data = {'display': asdict(display) if display else None,
            'width': args.width, 'height': args.height,
            'mode': 'blank' if args.blank else ('pattern' if args.pattern else ('projector' if args.projector else 'preview')),
            'effect': args.effect,
            'surface_controls': getattr(args, 'surface_controls', False),
            'media_library': {key: value.name for key, value in (library or {}).items()},
            'window_rect': window_rect}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(data, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def content_frames_for_state(content, state, now, *, effect, pattern=False):
    """Decode the current scene only; stale/lost targets cannot retain a frame."""
    if effect != 'media':
        return None, {}
    targets = [] if pattern else packet_targets(state.current(now))
    frames = content.frames((target['content_id'] for target in targets
                             if 'content_id' in target), now=now)
    default = (content.default_frame(now=now)
               if any('content_id' not in target for target in targets) else None)
    return default, frames


def main(argv=None):
    args = parse_args(argv)
    if args.list_displays:
        print(json.dumps([asdict(display) for display in list_displays()], indent=2))
        return 0
    display, calibration = prepare_output(args)
    state = PacketState(args.stale_after)
    count = 0
    pattern = args.pattern
    title = 'Gemini | Projector Output'
    created = False
    editor = None
    previous_image = np.zeros((args.height, args.width, 4), np.uint8)
    previous_image[..., 3] = 255
    start = time.monotonic()
    last_status = None
    last_content_errors = None
    overlay = not args.blank and not args.surface_controls and (args.diagnostics or (not args.fullscreen and not args.clean))
    library = load_media_library(args.media_library)
    # Validate every local media source before opening a socket/projector window.
    with MultiContentManager(library, args.media) as content, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as receiver:
        if not args.blank:
            receiver.bind((args.host, args.port))
            receiver.setblocking(False)
        print(f'Projector output: {"blank" if args.blank else "receiving object contours"}; {args.width}x{args.height}', flush=True)
        if display is not None:
            print(f'Display {display.index}: {display.name} at ({display.x}, {display.y})', flush=True)
        try:
            window_rect = None
            if not args.headless:
                window_rect = open_output_window(title, args, display)
                created = True
            if args.surface_controls:
                from projection_surface_editor import SurfaceEditor
                editor = SurfaceEditor(args.width, args.height, calibration,
                                       preview=not (args.projector or args.fullscreen),
                                       initial_effect=args.effect if args.effect in ('grid', 'ripple') else 'grid')
            write_ready_file(args.ready_file, args, display, window_rect, library)
            while True:
                if args.stop_file is not None and args.stop_file.exists():
                    return 0
                for _ in range(0 if args.blank else 64):
                    try:
                        raw, _ = receiver.recvfrom(MAX_PACKET_BYTES + 1)
                    except BlockingIOError:
                        break
                    if state.accept(raw):
                        count += 1
                if args.blank:
                    image = np.zeros((args.height, args.width, 4), np.uint8)
                    image[..., 3] = 255
                    state.render_status = 'blank'
                else:
                    moment = time.monotonic()
                    if editor is not None:
                        editor.update(state.current(moment), previous_image, moment)
                        if editor.closed:
                            return 0
                    default_frame, content_frames = content_frames_for_state(
                        content, state, moment, effect=args.effect, pattern=pattern)
                    image = render_frame(state, args.width, args.height, calibration,
                                         preview=not (args.projector or args.fullscreen), calibration_mode=pattern,
                                         marker_box=args.marker_box, effect=args.effect, now=moment,
                                         content_frame=default_frame, content_frames=content_frames,
                                         point_radius=args.point_radius, margin_px=args.margin_px,
                                         surface_settings=editor.settings if editor is not None else None)
                    if editor is not None and editor.paused:
                        image[..., :3] = 0
                        state.render_status = 'surface_paused_black'
                    previous_image = image
                    errors = tuple(sorted(content.errors.items()))
                    if errors != last_content_errors:
                        for content_id, error in errors:
                            print(f'Content {content_id}: black | {error}', flush=True)
                        last_content_errors = errors
                status = (state.render_status, state.last_error)
                if status != last_status:
                    print(f'Output: {status[0]}' + (f' | {status[1]}' if status[1] else ''), flush=True)
                    last_status = status
                if args.headless:
                    # Startup/unarmed heartbeats are valid packets with no target.
                    # Wait for visible geometry instead of exiting on the first black heartbeat.
                    ready = args.blank or pattern or (count >= args.frames and state.visible())
                    elapsed = time.monotonic() - start
                    if ready or elapsed >= args.timeout:
                        args.output.parent.mkdir(parents=True, exist_ok=True)
                        ok, encoded = cv2.imencode('.png', cv2.cvtColor(image, cv2.COLOR_RGBA2BGRA))
                        if not ok:
                            raise OSError('Preview PNG encoding failed.')
                        encoded.tofile(str(args.output))
                        result = {'accepted_packets': count, 'render_status': state.render_status,
                                  'last_error': state.last_error, 'output': str(args.output),
                                  'mode': 'blank' if args.blank else ('pattern' if pattern else ('projector' if args.projector else 'uncalibrated_preview')),
                                  'effect': args.effect,
                                  'touchdesigner_runtime_verified': False,
                                  'physical_alignment_verified': False}
                        args.output.with_suffix('.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
                        print(json.dumps(result), flush=True)
                        return 0 if ready and state.render_status in ('blank', 'calibration_pattern', 'uncalibrated_preview', 'calibrated_planar', 'local_affine_approximation') else 2
                    time.sleep(.01)
                    continue
                screen = cv2.cvtColor(image, cv2.COLOR_RGBA2BGR)
                if overlay:
                    label = f'{state.render_status} | packets {count} | P: pattern, Q/ESC: quit'
                    cv2.putText(screen, label, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, .48, (220, 220, 220), 1, cv2.LINE_AA)
                cv2.imshow(title, screen)
                key = cv2.waitKey(20) & 255
                if key in (27, ord('q'), ord('Q')) or cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                    return 0
                if not args.blank and not args.surface_controls and key in (ord('p'), ord('P')):
                    pattern = not pattern
        finally:
            if editor is not None:
                editor.close()
            if created:
                try:
                    cv2.destroyWindow(title)
                except cv2.error:
                    pass  # The user may already have closed the output window.


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, cv2.error) as exc:
        print(f'Projection preview failed: {exc}')
        raise SystemExit(1)

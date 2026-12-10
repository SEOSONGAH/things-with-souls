"""Boundary checks for native-size output and the standalone calibration path."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_display import Display, choose_display
from projection_preview import main, parse_args, prepare_output, write_ready_file, content_frames_for_state
from projection_calibrate import fit_calibration
from projection_render import PacketState, render_frame


PRIMARY = Display(1, r'\\.\DISPLAY1', 0, 0, 1920, 1080, True)
PROJECTOR = Display(2, r'\\.\DISPLAY2', 1920, 0, 1920, 1080, False)


def scene_packet(content_ids=('A', 'B')):
    targets = []
    for index, content_id in enumerate(content_ids):
        left, right = .05 + index * .32, .30 + index * .32
        target = {'id': index, 'label': 'object', 'confidence': .9, 'region': 'object',
                  'contours': [{'points': [[left, .15], [right, .15], [right, .85], [left, .85]], 'hole': False}],
                  'bbox_uv': [left, .15, right, .85], 'center_uv': [(left + right) / 2, .5], 'candidates': {}}
        if content_id is not None:
            target['content_id'] = content_id
        targets.append(target)
    return {'schema': 'gemini_td_projection', 'version': 2, 'session_id': 'test-media',
            'sequence': 0, 'sent_at_unix': 1., 'reason': 'selected_target',
            'source': {'width': 200, 'height': 100, 'frame_id': 1,
                       'held': False, 'static': False, 'depth_used': False}, 'targets': targets}


class DisplaySelectionTests(unittest.TestCase):
    def test_primary_is_never_chosen_for_projection(self):
        with patch('projection_display.list_displays', return_value=[PRIMARY]):
            with self.assertRaisesRegex(ValueError, 'No extended'):
                choose_display()
            with self.assertRaisesRegex(ValueError, 'primary'):
                choose_display(1)

    def test_explicit_display_cannot_fall_back_when_disconnected(self):
        with patch('projection_display.list_displays', return_value=[PRIMARY, PROJECTOR]):
            self.assertEqual(choose_display(), PROJECTOR)
            with self.assertRaisesRegex(ValueError, 'not connected'):
                choose_display(3)

    def test_multiple_secondary_displays_require_an_explicit_selection(self):
        third = Display(3, r'\\.\DISPLAY3', -1280, 0, 1280, 720, False)
        with patch('projection_display.list_displays', return_value=[PRIMARY, PROJECTOR, third]):
            with self.assertRaisesRegex(ValueError, 'Multiple'):
                choose_display()
            self.assertEqual(choose_display(3), third)


class OutputGeometryTests(unittest.TestCase):
    def test_fullscreen_uses_physical_pixels_and_keeps_negative_monitor_origin(self):
        projector = Display(2, 'LEFT', -1920, -120, 1920, 1080, False)
        args = parse_args(['--fullscreen', '--pattern'])
        with patch('projection_preview.choose_display', return_value=projector):
            selected, calibration = prepare_output(args)
        self.assertEqual((args.width, args.height), (1920, 1080))
        self.assertEqual((selected.x, selected.y), (-1920, -120))
        self.assertIsNone(calibration)

    def test_explicit_resolution_cannot_silently_stretch_calibration(self):
        args = parse_args(['--fullscreen', '--pattern', '--width', '1280', '--height', '720'])
        with patch('projection_preview.choose_display', return_value=PROJECTOR):
            with self.assertRaisesRegex(ValueError, 'native display'):
                prepare_output(args)

    def test_uncalibrated_preview_cannot_become_fullscreen_output(self):
        with self.assertRaisesRegex(ValueError, 'Fullscreen output requires'):
            prepare_output(parse_args(['--fullscreen']))

    def test_blank_fullscreen_is_allowed_without_calibration(self):
        with patch('projection_preview.choose_display', return_value=PROJECTOR):
            display, calibration = prepare_output(parse_args(['--fullscreen', '--blank']))
        self.assertEqual(display, PROJECTOR)
        self.assertIsNone(calibration)

    def test_missing_calibration_fails_before_opening_a_window(self):
        with patch('projection_preview.cv2.namedWindow') as window:
            with self.assertRaisesRegex(ValueError, 'requires --calibration'):
                main(['--projector'])
            window.assert_not_called()

    def test_saved_calibration_dimensions_must_match_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'calibration.json'
            data = fit_calibration([[30, 30], [610, 30], [610, 450], [30, 450]],
                                   [640, 480], [1280, 720])
            path.write_text(json.dumps(data), encoding='utf-8')
            args = parse_args(['--fullscreen', '--projector', '--calibration', str(path)])
            with patch('projection_preview.choose_display', return_value=PROJECTOR):
                with self.assertRaisesRegex(ValueError, 'output size differs'):
                    prepare_output(args)

    def test_default_windowed_preview_stays_1280_by_720(self):
        args = parse_args([])
        display, calibration = prepare_output(args)
        self.assertEqual((args.width, args.height), (1280, 720))
        self.assertIsNone(display)
        self.assertIsNone(calibration)

    def test_invalid_marker_geometry_is_rejected_before_projection(self):
        for box in (['.8', '.2', '.2', '.8'], ['-.1', '.2', '.8', '.8'],
                    ['.2', '.2', 'nan', '.8']):
            with self.subTest(box=box), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(['--pattern', '--marker-box', *box])

    def test_headless_does_not_accept_display_output_flags(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse_args(['--headless', '--fullscreen', '--pattern'])

    def test_default_effect_is_temporary_points_and_media_requires_a_real_path(self):
        self.assertEqual(parse_args([]).effect, 'points')
        for arguments in (['--effect', 'media'], ['--media', 'file.png'],
                          ['--point-radius', '0'], ['--margin-px', '-1']):
            with self.subTest(arguments=arguments), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(arguments)

    def test_media_library_can_supply_media_without_legacy_default(self):
        args = parse_args(['--effect', 'media', '--media-library', 'library.json'])
        self.assertEqual(args.media_library, Path('library.json'))
        self.assertIsNone(args.media)
        self.assertEqual(parse_args(['--media-library', 'library.json']).effect, 'points')

    def test_invalid_media_fails_before_socket_and_output_window_are_created(self):
        with tempfile.TemporaryDirectory() as folder:
            invalid = Path(folder) / 'invalid.png'
            invalid.write_bytes(b'not an image')
            with patch('projection_preview.socket.socket') as receiver, \
                    patch('projection_preview.cv2.namedWindow') as window, self.assertRaises(ValueError):
                main(['--headless', '--effect', 'media', '--media', str(invalid)])
            receiver.assert_not_called()
            window.assert_not_called()

    def test_all_library_files_are_prevalidated_before_socket_or_window(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            valid, invalid = root / 'valid.png', root / 'invalid.png'
            cv2.imencode('.png', np.zeros((4, 4, 3), np.uint8))[1].tofile(valid)
            invalid.write_bytes(b'invalid image')
            library = root / 'library.json'
            library.write_text(json.dumps({'version': 1, 'slots': {'A': str(valid), 'B': str(invalid)}}), encoding='utf-8')
            with patch('projection_preview.socket.socket') as receiver, \
                    patch('projection_preview.open_output_window') as window, self.assertRaises(ValueError):
                main(['--effect', 'media', '--media-library', str(library)])
            receiver.assert_not_called()
            window.assert_not_called()


class StandalonePatternTests(unittest.TestCase):
    def test_blank_ignores_target_input_and_never_calls_the_object_renderer(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'black.png'
            with patch('projection_preview.render_frame') as renderer, \
                    patch('projection_preview.PacketState.accept') as accept, \
                    patch('projection_preview.socket.socket') as socket_factory:
                self.assertEqual(main(['--headless', '--blank', '--width', '120', '--height', '80',
                                       '--output', str(output)]), 0)
            renderer.assert_not_called()
            accept.assert_not_called()
            receiver = socket_factory.return_value.__enter__.return_value
            receiver.bind.assert_not_called()
            receiver.recvfrom.assert_not_called()
            pixels = cv2.imdecode(np.fromfile(output, np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertFalse(pixels[..., :3].any())
            self.assertTrue(np.all(pixels[..., 3] == 255))

    def test_custom_marker_box_reaches_saved_pattern_and_ready_metadata(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / 'markers.png'
            ready = Path(folder) / 'ready.json'
            result = main(['--headless', '--pattern', '--width', '200', '--height', '100',
                           '--marker-box', '.3', '.3', '.7', '.7', '--port', str(port),
                           '--output', str(output), '--ready-file', str(ready)])
            self.assertEqual(result, 0)
            image = cv2.imdecode(np.fromfile(output, np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertEqual(image.shape[:2], (100, 200))
            # The requested top-left marker is white at its crosshair. The old
            # default marker location must remain black so both programs agree.
            self.assertTrue(np.all(image[30, 60, :3] == 255))
            self.assertTrue(np.all(image[15, 30, :3] == 0))
            status = json.loads(ready.read_text(encoding='utf-8'))
            self.assertEqual([status['width'], status['height']], [200, 100])
            self.assertEqual(status['mode'], 'pattern')
            self.assertEqual(status['effect'], 'points')
            self.assertIsNone(status['window_rect'])

    def test_calibration_pattern_does_not_decode_unused_media_and_keeps_point_settings(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / 'source.png'
            pixels = np.full((12, 10, 3), (30, 60, 90), np.uint8)
            ok, encoded = cv2.imencode('.png', pixels)
            self.assertTrue(ok)
            encoded.tofile(str(source))
            with patch('projection_preview.render_frame', wraps=render_frame) as render:
                result = main(['--headless', '--pattern', '--width', '200', '--height', '100',
                               '--effect', 'media', '--media', str(source), '--point-radius', '11',
                               '--margin-px', '7', '--port', str(port), '--output', str(Path(folder) / 'out.png')])
            self.assertEqual(result, 0)
            kwargs = render.call_args.kwargs
            self.assertEqual(kwargs['effect'], 'media')
            self.assertEqual(kwargs['point_radius'], 11)
            self.assertEqual(kwargs['margin_px'], 7)
            self.assertIsNone(kwargs['content_frame'])
            self.assertEqual(kwargs['content_frames'], {})

    def test_existing_stop_request_does_not_render_or_save(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        with tempfile.TemporaryDirectory() as folder:
            stop = Path(folder) / 'stop'
            stop.touch()
            output = Path(folder) / 'not-written.png'
            self.assertEqual(main(['--headless', '--pattern', '--port', str(port),
                                   '--stop-file', str(stop), '--output', str(output)]), 0)
            self.assertFalse(output.exists())


class PerObjectMediaTests(unittest.TestCase):
    def test_active_slots_default_and_stale_targets_select_only_needed_frames(self):
        state = PacketState(2.)
        state.accept(json.dumps(scene_packet(('A', 'A', None))).encode(), now=10.)
        content = Mock()
        content.frames.side_effect = lambda ids, now: dict.fromkeys(ids, 'rgb')
        default, frames = content_frames_for_state(content, state, 10., effect='media')
        self.assertEqual(frames, {'A': 'rgb'})
        content.default_frame.assert_called_once_with(now=10.)
        self.assertIs(default, content.default_frame.return_value)
        content.default_frame.reset_mock()
        default, frames = content_frames_for_state(content, state, 12.1, effect='media')
        self.assertIsNone(default)
        self.assertEqual(frames, {})
        content.default_frame.assert_not_called()
        self.assertFalse(render_frame(state, 200, 100, now=12.1, effect='media', content_frames=frames)[..., :3].any())

    def test_points_and_bands_do_not_decode_slots(self):
        for effect in ('points', 'bands'):
            content = Mock()
            self.assertEqual(content_frames_for_state(content, Mock(), 10., effect=effect), (None, {}))
            content.frames.assert_not_called()
            content.default_frame.assert_not_called()

    def test_headless_receiver_routes_different_slots_and_blacks_unknown_slot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            slots = {}
            for key, bgr in (('A', (0, 0, 240)), ('B', (0, 230, 0))):
                path = root / f'{key}.png'
                cv2.imencode('.png', np.full((30, 30, 3), bgr, np.uint8))[1].tofile(path)
                slots[key] = str(path)
            library = root / 'library.json'
            library.write_text(json.dumps({'version': 1, 'slots': slots}), encoding='utf-8')
            output, ready = root / 'out.png', root / 'ready.json'
            packet = json.dumps(scene_packet(('A', 'B', 'H'))).encode()
            stdout = io.StringIO()
            with patch('projection_preview.socket.socket') as factory, redirect_stdout(stdout):
                receiver = factory.return_value.__enter__.return_value
                receiver.recvfrom.side_effect = [(packet, ('127.0.0.1', 1)), BlockingIOError]
                result = main(['--headless', '--width', '200', '--height', '100', '--margin-px', '0',
                               '--effect', 'media', '--media-library', str(library),
                               '--output', str(output), '--ready-file', str(ready)])
            self.assertEqual(result, 0)
            pixels = cv2.imdecode(np.fromfile(output, np.uint8), cv2.IMREAD_UNCHANGED)
            np.testing.assert_array_equal(pixels[50, 35, :3], [0, 0, 240])
            np.testing.assert_array_equal(pixels[50, 100, :3], [0, 230, 0])
            self.assertFalse(pixels[:, 135:, :3].any())
            self.assertIn('Content H: black', stdout.getvalue())
            metadata = json.loads(ready.read_text(encoding='utf-8'))
            self.assertEqual(metadata['media_library'], {'A': 'A.png', 'B': 'B.png'})
            self.assertIn('content H', json.loads(output.with_suffix('.json').read_text())['last_error'])


if __name__ == '__main__':
    unittest.main()

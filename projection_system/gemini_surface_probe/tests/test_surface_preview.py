"""Receiver/editor integration without opening windows or camera hardware."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_preview import main, parse_args
from projection_render import render_frame
from test_projection_preview import scene_packet


class SurfacePreviewTests(unittest.TestCase):
    def test_editing_cannot_expose_pattern_diagnostics_or_open_headless_windows(self):
        for incompatible in ('--pattern', '--blank', '--headless', '--diagnostics'):
            with self.subTest(option=incompatible), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(['--surface-controls', incompatible])
        for effect in ('grid', 'ripple'):
            self.assertEqual(parse_args(['--effect', effect, '--headless']).effect, effect)

    def run_editor(self, editor, keys):
        shown = []
        factory = Mock(return_value=editor)
        receiver = Mock()
        incoming = [json.dumps(scene_packet((None,))).encode()]

        def receive(_size):
            if incoming:
                return incoming.pop(0), ('127.0.0.1', 1234)
            raise BlockingIOError

        receiver.recvfrom.side_effect = receive
        with patch.dict(sys.modules, {'projection_surface_editor': SimpleNamespace(SurfaceEditor=factory)}), \
                patch('projection_preview.socket.socket') as socket_factory, \
                patch('projection_preview.open_output_window', return_value=(0, 0, 200, 100)), \
                patch('projection_preview.cv2.imshow', side_effect=lambda title, frame: shown.append(frame.copy())), \
                patch('projection_preview.cv2.waitKey', side_effect=keys), \
                patch('projection_preview.cv2.getWindowProperty', return_value=1), \
                patch('projection_preview.cv2.destroyWindow') as destroy, \
                patch('projection_preview.render_frame', wraps=render_frame) as renderer, \
                redirect_stdout(io.StringIO()):
            socket_factory.return_value.__enter__.return_value = receiver
            result = main(['--surface-controls', '--effect', 'grid', '--width', '200', '--height', '100'])
        return result, shown, renderer, destroy

    def test_pause_blackens_every_pixel_and_p_cannot_enable_unclipped_markers(self):
        editor = SimpleNamespace(settings={}, paused=True, closed=False, update=Mock(), close=Mock())
        result, shown, renderer, destroy = self.run_editor(editor, [ord('p'), ord('q')])
        self.assertEqual(result, 0)
        self.assertEqual(len(shown), 2)
        self.assertTrue(all(not image.any() for image in shown))
        self.assertTrue(all(not call.kwargs['calibration_mode'] for call in renderer.call_args_list))
        self.assertTrue(all(call.kwargs['surface_settings'] is editor.settings for call in renderer.call_args_list))
        editor.close.assert_called_once()
        destroy.assert_called_once()

    def test_closing_editor_stops_output_before_another_frame_is_shown(self):
        editor = SimpleNamespace(settings={}, paused=False, closed=True, update=Mock(), close=Mock())
        result, shown, renderer, destroy = self.run_editor(editor, [])
        self.assertEqual(result, 0)
        self.assertEqual(shown, [])
        renderer.assert_not_called()
        editor.close.assert_called_once()
        destroy.assert_called_once()


if __name__ == '__main__':
    unittest.main()

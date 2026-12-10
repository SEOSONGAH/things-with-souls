"""Selection, per-object media, and clearing across the real sender/renderer."""
import json
from pathlib import Path
import sys
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from auto_segment import DetectedObject
from projection_bridge import ProjectionPublisher, build_multi_packet, encode_packet
from projection_render import PacketState, render_frame
from test_projection_bridge import FakeSocket
from test_rgbd_app import plane_frame


class TwoObjects:
    model_info = {'source': 'test fixture'}
    last_inference_ms = 0.

    def predict(self, color):
        objects = []
        for left in (10, 95):
            mask = np.zeros(color.shape[:2], np.uint8)
            mask[20:100, left:left+50] = 255
            objects.append(DetectedObject(mask, (left, 20, left+50, 100), 73, 'book', .9))
        return objects


class MultiObjectProjectionTests(unittest.TestCase):
    def make_ui(self):
        ui = AutoAimUI(parse_args(['--projection-mode', '--multi-object', '--no-refine']), TwoObjects())
        ui.analyze(plane_frame())
        ui.media_library = {'A': Path('eyes.mp4'), 'B': Path('second.mp4')}
        sock = FakeSocket()
        ui.projection = ProjectionPublisher(sock=sock)
        self.addCleanup(ui.projection.close)
        return ui, sock, [obj.track_id for obj in ui.objects]

    def test_explicit_selection_only_and_each_object_gets_its_own_video(self):
        ui, sock, ids = self.make_ui()
        ui.handle_key(ord('p'))
        self.assertEqual(ui.projection.active_ids, ())
        for object_id in ids:
            ui.hold_object(object_id)
        ui.cycle_object_media(ids[1])
        ui.handle_key(ord('p'))
        packet = json.loads(sock.messages[-1][0])
        self.assertEqual(packet['version'], 2)
        self.assertNotIn('target', packet)
        self.assertEqual([t['content_id'] for t in packet['targets']], ['A', 'B'])
        self.assertTrue(ui.frozen)
        state = PacketState()
        self.assertTrue(state.accept(sock.messages[-1][0], now=10.))
        red = np.full((20, 20, 3), (255, 0, 0), np.uint8)
        blue = np.full((20, 20, 3), (0, 0, 255), np.uint8)
        image = render_frame(state, 160, 120, now=10., effect='media', content_frames={'A': red, 'B': blue})
        np.testing.assert_array_equal(image[60, 35, :3], (255, 0, 0))
        np.testing.assert_array_equal(image[60, 120, :3], (0, 0, 255))
        self.assertFalse(image[60, 75, :3].any())

    def test_deselecting_clears_all_before_explicit_restart(self):
        ui, sock, ids = self.make_ui()
        for object_id in ids:
            ui.hold_object(object_id)
        ui.handle_key(ord('p'))
        ui.hold_object(ids[0])
        self.assertEqual(json.loads(sock.messages[-1][0])['targets'], [])
        ui.handle_key(ord('p'))
        self.assertEqual([t['id'] for t in json.loads(sock.messages[-1][0])['targets']], [ids[1]])

    def test_media_change_and_resume_disarm_and_clear_identity_assignments(self):
        ui, sock, ids = self.make_ui()
        for object_id in ids:
            ui.hold_object(object_id)
        ui.handle_key(ord('p'))
        ui.render()
        rect, key, enabled = next(button for button in ui.projection_buttons if button[1] == ord('2'))
        ui.mouse(cv2.EVENT_LBUTTONDOWN, rect[0] + 5, rect[1] + 5, 0, None)
        ui.handle_key(ui.pending_key)
        self.assertEqual(ui.media_assignments[ids[1]], 'B')
        self.assertEqual(json.loads(sock.messages[-1][0])['targets'], [])
        ui.handle_key(ord('p'))
        ui.handle_key(32)
        self.assertEqual(ui.selected_ids, set())
        self.assertEqual(ui.media_assignments, {})
        self.assertEqual(json.loads(sock.messages[-1][0])['targets'], [])

    def test_lost_target_is_removed_without_substituting_and_stale_clears_all(self):
        ui, sock, ids = self.make_ui()
        ui.objects = ui.objects[1:]
        packet = build_multi_packet(ui, session_id='multi', sequence=0, object_ids=ids)
        self.assertEqual([target['id'] for target in packet['targets']], [ids[1]])
        self.assertEqual(packet['excluded_ids'], [ids[0]])
        state = PacketState()
        self.assertTrue(state.accept(encode_packet(packet), now=0.))
        self.assertFalse(render_frame(state, 160, 120, now=3., effect='points')[..., :3].any())
        packet = build_multi_packet(ui, session_id='multi', sequence=1, object_ids=ids, source_stale=True)
        self.assertEqual(packet['targets'], [])

    def test_invalid_and_excessive_selection_does_not_emit_partial_old_state(self):
        ui, sock, ids = self.make_ui()
        for selection in (ids + ids, list(range(9)), [-1], ['bad']):
            packet = build_multi_packet(ui, session_id='multi', sequence=0, object_ids=selection)
            self.assertEqual(packet['targets'], [])
            self.assertEqual(packet['reason'], 'invalid_target_ids')


if __name__ == '__main__':
    unittest.main()

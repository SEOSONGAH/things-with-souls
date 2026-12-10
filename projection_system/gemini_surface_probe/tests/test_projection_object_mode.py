"""Projection uses the whole observed silhouette, independently of aiming rows."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np
import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from projection_bridge import build_packet, projection_region, ProjectionPublisher
from test_projection_bridge import FakeSocket
from test_rgbd_app import Detector, plane_frame


class ObjectProjectionTests(unittest.TestCase):
    def make_ui(self, output='unused'):
        ui = AutoAimUI(parse_args(['--projection-mode', '--rgb-only', '--no-refine',
                                   '--output', str(output)]), Detector())
        ui.analyze(plane_frame())
        return ui

    def test_dedicated_mode_defaults_to_entire_object_legacy_mode_unchanged(self):
        self.assertEqual(parse_args(['--projection-mode']).project_region, 'object')
        self.assertEqual(parse_args([]).project_region, 'aim')
        self.assertEqual(parse_args(['--projection-mode', '--project-region', 'aim']).project_region, 'aim')

    def test_invalid_aiming_row_does_not_prevent_object_projection(self):
        ui = self.make_ui()
        ui.target.valid = False
        ui.target.candidates = {}
        ui.target.mask[:] = 0
        packet = build_packet(ui, session_id='whole-object', sequence=0, object_id=ui.selected_id)
        self.assertEqual(packet['target']['region'], 'object')
        self.assertEqual(packet['target']['candidates'], {})
        self.assertTrue(ui.outline_ready())
        mask, region = projection_region(ui, ui.selected_id)
        np.testing.assert_array_equal(mask, ui.refined_masks[ui.selected_id])

    def test_full_outline_holes_and_bbox_are_transmitted(self):
        ui = self.make_ui()
        ui.refined_masks[ui.selected_id][40:60, 60:80] = 0
        ui.target.mask = np.zeros_like(ui.target.mask)
        ui.target.valid = False
        packet = build_packet(ui, session_id='holes', sequence=0, object_id=ui.selected_id)
        self.assertTrue(any(ring['hole'] for ring in packet['target']['contours']))
        np.testing.assert_allclose(packet['target']['bbox_uv'],
                                   np.array([40, 20, 119, 99]) / [159, 119, 159, 119], atol=1e-7)

    def test_clipped_or_lost_object_clears_output(self):
        ui = self.make_ui()
        ui.refined_masks[ui.selected_id][0:25, 60:80] = 255
        packet = build_packet(ui, session_id='clipped', sequence=0, object_id=ui.selected_id)
        self.assertIsNone(packet['target'])
        self.assertEqual(packet['reason'], 'clipped_object_outline')
        ui.objects = []
        self.assertIsNone(build_packet(ui, session_id='lost', sequence=1, object_id=1)['target'])

    def test_resuming_live_clears_armed_snapshot_immediately(self):
        ui = self.make_ui()
        sock = FakeSocket()
        ui.projection = ProjectionPublisher(sock=sock)
        self.addCleanup(ui.projection.close)
        ui.frozen = True
        ui.handle_key(ord('p'))
        self.assertIsNotNone(json.loads(sock.messages[-1][0])['target'])
        self.assertEqual(ui.handle_key(32), 'resumed')
        self.assertIsNone(ui.projection.armed_id)
        self.assertIsNone(json.loads(sock.messages[-1][0])['target'])
        self.assertIsNone(ui.frame)

    def test_degenerate_outline_is_not_shown_as_ready(self):
        ui = self.make_ui()
        mask = ui.refined_masks[ui.selected_id]
        mask[:] = 0
        mask[50, 50:65] = 255
        self.assertFalse(ui.outline_ready())
        packet = build_packet(ui, session_id='thin', sequence=0, object_id=ui.selected_id)
        self.assertIsNone(packet['target'])

    def test_selecting_another_object_clears_old_projected_snapshot(self):
        ui = self.make_ui()
        sock = FakeSocket()
        ui.projection = ProjectionPublisher(sock=sock)
        self.addCleanup(ui.projection.close)
        ui.handle_key(ord('p'))
        ui.hold_object(ui.selected_id + 1)
        self.assertIsNone(ui.projection.armed_id)
        self.assertIsNone(json.loads(sock.messages[-1][0])['target'])

    def test_camera_point_preview_is_clipped_to_silhouette_and_holes(self):
        ui = self.make_ui()
        ui.refined_masks[ui.selected_id][40:60, 60:80] = 0
        frame = ui.camera_points_preview()
        lit = np.any(frame[..., :3] > 0, axis=2)
        self.assertTrue(lit.any())
        self.assertFalse(np.any(lit & (ui.refined_masks[ui.selected_id] == 0)))
        self.assertEqual(ui.render().dtype, np.uint8)

    def test_preview_done_button_returns_without_enabling_projection(self):
        ui = self.make_ui()
        ui.render()
        rect, key, enabled = ui.projection_buttons[0]
        ui.mouse(cv2.EVENT_LBUTTONDOWN, (rect[0] + rect[2]) // 2,
                 (rect[1] + rect[3]) // 2, 0, None)
        self.assertEqual(ui.pending_key, ord('q'))
        self.assertIsNone(ui.projection)

    def test_projection_button_holds_frame_and_resume_clears_output(self):
        ui = self.make_ui()
        sock = FakeSocket()
        ui.projection = ProjectionPublisher(sock=sock)
        self.addCleanup(ui.projection.close)
        ui.render()
        rect, key, enabled = ui.projection_buttons[0]
        ui.mouse(cv2.EVENT_LBUTTONDOWN, rect[0] + 5, rect[1] + 5, 0, None)
        ui.handle_key(ui.pending_key)
        self.assertTrue(ui.frozen)
        self.assertIsNotNone(json.loads(sock.messages[-1][0])['target'])
        self.assertEqual(ui.handle_key(32), 'resumed')
        self.assertIsNone(json.loads(sock.messages[-1][0])['target'])

    def test_snapshot_saves_full_mask_when_aim_candidates_are_invalid(self):
        with tempfile.TemporaryDirectory() as folder:
            ui = self.make_ui(folder)
            ui.target.valid = False
            ui.target.candidates = {}
            saved = ui.save()
            record = json.loads((saved / 'projection.json').read_text(encoding='utf-8'))
            self.assertEqual(record['mode'], 'object_boundary_projection')
            self.assertEqual(record['packet']['target']['region'], 'object')
            self.assertFalse(record['physical_alignment_verified'])
            self.assertTrue((saved / 'points_camera.png').is_file())


if __name__ == '__main__':
    unittest.main()

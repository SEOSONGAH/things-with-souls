"""RGB-D candidate integration: real array ownership, validity and replay.

These tests use calibrated synthetic planes and a detector test double. They
exercise application integration without a camera or neural model weights.
"""
from pathlib import Path
import json
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from auto_segment import DetectedObject
from camera import FrameBundle
from rgb_camera import RGBFrame
from rgbd_io import load_rgbd


SHAPE = (120, 160)


def detection():
    mask = np.zeros(SHAPE, np.uint8)
    mask[20:100, 40:120] = 255
    return DetectedObject(mask, (40, 20, 120, 100), 73, 'book', .9)


def plane_frame(z=1.0, index=1):
    v, u = np.indices(SHAPE, dtype=np.float32)
    depth = np.full(SHAPE, z, np.float32)
    points = np.stack(((u - 80) * depth / 180, (v - 60) * depth / 180, depth), axis=-1)
    return FrameBundle(
        np.full((*SHAPE, 3), 85, np.uint8), points, depth,
        {'fx': 180., 'fy': 180., 'cx': 80., 'cy': 60., 'distortion_model': 'NONE',
         'distortion': [0.] * 8, 'width': SHAPE[1], 'height': SHAPE[0]},
        {'source': 'synthetic_test_plane', 'units': 'metres',
         'coordinate_frame': 'color optical: +X right, +Y down, +Z forward',
         'color_frame_index': index, 'color_timestamp_ms': float(index * 100),
         'depth_timestamp_ms': float(index * 100), 'depth_used': True,
         'nested': {'tag': 'original'}},
    )


class Detector:
    def __init__(self):
        self.calls = 0
        self.last_inference_ms = 1.0
        self.model_info = {'inference_location': 'test', 'depth_used': False}

    def predict(self, color):
        self.calls += 1
        return [detection()]


class RGBDAppTests(unittest.TestCase):
    def make_ui(self, output='unused'):
        args = parse_args(['--headless', '--no-refine', '--output', str(output)])
        detector = Detector()
        return AutoAimUI(args, detector), detector

    def estimates(self, ui):
        return ui.depth_estimates[ui.selected_id]

    def test_default_live_mode_is_rgbd_and_rgb_only_is_explicit(self):
        self.assertFalse(parse_args([]).rgb_only)
        self.assertTrue(parse_args(['--rgb-only']).rgb_only)
        self.assertEqual(parse_args(['--replay', 'saved']).replay, Path('saved'))

    def test_planar_candidate_xyz_matches_exact_pixel_and_normal_faces_camera(self):
        ui, _ = self.make_ui()
        frame = plane_frame()
        ui.analyze(frame)
        self.assertTrue(ui.target.valid)
        for key, measurement in self.estimates(ui).items():
            u, v = ui.target.candidates[key]
            self.assertTrue(measurement.depth_valid, measurement.reason)
            self.assertTrue(measurement.surface_valid, measurement.reason)
            self.assertTrue(measurement.normal_valid, measurement.reason)
            np.testing.assert_allclose(measurement.point_m, frame.points_m[v, u], atol=1e-7)
            self.assertLess(float(np.dot(measurement.normal, measurement.point_m)), 0)
            self.assertAlmostEqual(float(np.linalg.norm(measurement.normal)), 1.0, places=6)
        self.assertEqual(ui.render().dtype, np.uint8)

    def test_missing_candidate_depth_is_not_replaced_by_valid_neighbors(self):
        ui, _ = self.make_ui()
        frame = plane_frame()
        frame.points_m[60, 79] = np.nan
        frame.depth_m[60, 79] = np.nan
        ui.analyze(frame)
        self.assertEqual(ui.target.candidates['C'], (79, 60))
        center = self.estimates(ui)['C']
        self.assertFalse(center.depth_valid)
        self.assertFalse(center.normal_valid)
        self.assertIsNone(center.point_m)
        self.assertIsNone(center.normal)
        self.assertTrue(self.estimates(ui)['L'].depth_valid)
        self.assertTrue(self.estimates(ui)['R'].depth_valid)

    def test_exact_depth_can_exist_while_normal_is_rejected(self):
        ui, _ = self.make_ui()
        frame = plane_frame()
        point = frame.points_m[60, 79].copy()
        frame.points_m[49:72, 68:91] = np.nan
        frame.depth_m[49:72, 68:91] = np.nan
        frame.points_m[60, 79] = point
        frame.depth_m[60, 79] = point[2]
        ui.analyze(frame)
        center = self.estimates(ui)['C']
        self.assertTrue(center.depth_valid)
        self.assertFalse(center.normal_valid)
        np.testing.assert_allclose(center.point_m, point)
        self.assertIsNone(center.normal)

    def test_rgbd_snapshot_owns_arrays_and_nested_metadata_and_stays_frozen(self):
        ui, detector = self.make_ui()
        frame = plane_frame(index=3)
        ui.analyze(frame)
        original_point = self.estimates(ui)['C'].point_m.copy()
        frame.color_bgr.fill(0)
        frame.points_m.fill(np.nan)
        frame.depth_m.fill(np.nan)
        frame.intrinsics['fx'] = 1
        frame.metadata['nested']['tag'] = 'changed'
        self.assertEqual(int(ui.frame.color_bgr[0, 0, 0]), 85)
        self.assertEqual(ui.frame.intrinsics['fx'], 180.)
        self.assertEqual(ui.frame.metadata['nested']['tag'], 'original')
        ui.handle_key(ord('2'))
        ui.analyze(plane_frame(z=2., index=4))
        self.assertEqual(detector.calls, 1)
        np.testing.assert_allclose(self.estimates(ui)['C'].point_m, original_point)
        ui.handle_key(32)
        self.assertIsNone(ui.frame)
        self.assertEqual(ui.depth_estimates, {})

    def test_changed_candidate_row_remeasures_that_pixel_in_same_depth_frame(self):
        ui, _ = self.make_ui()
        frame = plane_frame()
        ui.analyze(frame)
        before_uv = ui.target.candidates['C']
        before_xyz = self.estimates(ui)['C'].point_m.copy()
        ui.handle_key(ord('j'))
        after_uv = ui.target.candidates['C']
        self.assertGreater(after_uv[1], before_uv[1])
        measured = self.estimates(ui)['C']
        np.testing.assert_allclose(measured.point_m, frame.points_m[after_uv[1], after_uv[0]])
        self.assertGreater(measured.point_m[1], before_xyz[1])

    def test_rgb_only_frame_has_no_invented_xyz(self):
        ui, _ = self.make_ui()
        rgb = RGBFrame(np.full((*SHAPE, 3), 85, np.uint8), {'source': 'rgb_only_test', 'depth_used': False})
        ui.analyze(rgb)
        self.assertTrue(ui.target.valid)
        self.assertEqual(ui.depth_estimates, {})
        self.assertEqual(ui.render().dtype, np.uint8)

    def test_depth_view_toggle_renders_depth_and_never_invents_rgb_only_depth(self):
        ui, _ = self.make_ui()
        frame = plane_frame()
        frame.points_m[0, 0] = np.nan
        frame.depth_m[0, 0] = np.nan
        ui.analyze(frame)
        np.testing.assert_array_equal(ui.render()[0, 0], [85, 85, 85])
        ui.handle_key(ord('m'))
        self.assertTrue(ui.show_mask)
        ui.handle_key(ord('d'))
        self.assertTrue(ui.depth_view)
        self.assertFalse(ui.show_mask)
        depth_view = ui.render()
        np.testing.assert_array_equal(depth_view[0, 0], [0, 0, 0])
        self.assertFalse(np.array_equal(depth_view[0, 10], [85, 85, 85]))
        ui.handle_key(ord('d'))
        self.assertFalse(ui.depth_view)
        np.testing.assert_array_equal(ui.render()[0, 10], [85, 85, 85])

        rgb_ui, _ = self.make_ui()
        rgb_ui.analyze(RGBFrame(frame.color_bgr.copy(), {'source': 'rgb_only_test', 'depth_used': False}))
        rgb_ui.handle_key(ord('d'))
        self.assertFalse(rgb_ui.depth_view)
        np.testing.assert_array_equal(rgb_ui.render()[0, 10], [85, 85, 85])

    def test_rgbd_save_and_replay_preserve_exact_frame_and_per_candidate_status(self):
        with tempfile.TemporaryDirectory() as directory:
            ui, _ = self.make_ui(Path(directory) / '깊이 기록')
            original = plane_frame(index=7)
            ui.analyze(original)
            ui.handle_key(ord('3'))
            folder = ui.save()
            record = json.loads((folder / 'candidates.json').read_text(encoding='utf-8'))
            self.assertEqual(record['schema_version'], 5)
            self.assertTrue(record['depth_used'])
            self.assertIn('coordinate_frame_3d', record)
            self.assertTrue(record['selected_measurement_3d']['depth_valid'])
            selected = next(obj for obj in record['objects'] if obj['id'] == record['selected_object_id'])
            self.assertTrue(selected['depth_used'])
            self.assertFalse(selected['detection_depth_used'])
            self.assertEqual(set(selected['measurements_3d']), {'L', 'C', 'R'})
            self.assertEqual(record['selected_measurement_3d'], selected['measurements_3d']['R'])
            self.assertTrue((folder / 'frame.npz').is_file())
            self.assertTrue((folder / 'rgbd_frame.json').is_file())
            replay = load_rgbd(folder)
            np.testing.assert_array_equal(replay.color_bgr, original.color_bgr)
            np.testing.assert_array_equal(replay.points_m, original.points_m)
            np.testing.assert_array_equal(replay.depth_m, original.depth_m)
            self.assertEqual(replay.intrinsics, original.intrinsics)
            self.assertEqual(replay.metadata['color_frame_index'], 7)


if __name__ == '__main__':
    unittest.main()

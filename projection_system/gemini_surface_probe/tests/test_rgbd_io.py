from pathlib import Path
import json
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from camera import FrameBundle
from rgb_camera import RGBFrame
from rgbd_io import copy_frame, has_depth, load_rgbd, save_rgbd


def rgbd_frame():
    h, w = 20, 30
    vv, uu = np.mgrid[:h, :w]
    z = np.ones((h, w), np.float32)
    xyz = np.stack(((uu - 14.5) / 50, (vv - 9.5) / 50, z), axis=-1).astype(np.float32)
    xyz[2, 4] = np.nan
    z[2, 4] = np.nan
    return FrameBundle(np.full((h, w, 3), 80, np.uint8), xyz, z,
                       {'fx':50., 'fy':50., 'cx':14.5, 'cy':9.5, 'width':w, 'height':h,
                        'distortion_model':'NONE', 'distortion':[0.] * 8},
                       {'units':'m', 'source':'test_only', 'timestamps':{'color':10., 'depth':10.}})


class RGBDIOTests(unittest.TestCase):
    def test_owned_rgbd_copy_preserves_projector_and_does_not_share_mutable_state(self):
        original = rgbd_frame()
        projector = lambda points: np.full((len(points), 2), 2.0)
        original._projector = projector
        owned = copy_frame(original)
        self.assertTrue(has_depth(owned))
        self.assertIs(owned._projector, projector)
        original.color_bgr.fill(0)
        original.points_m.fill(0)
        original.depth_m.fill(0)
        original.intrinsics['distortion'][0] = 10
        original.metadata['timestamps']['depth'] = 99
        self.assertEqual(owned.color_bgr[0,0,0], 80)
        self.assertEqual(owned.points_m[0,0,2], 1)
        self.assertEqual(owned.depth_m[0,0], 1)
        self.assertEqual(owned.intrinsics['distortion'][0], 0)
        self.assertEqual(owned.metadata['timestamps']['depth'], 10)

    def test_rgb_only_copy_cannot_be_saved_as_measured_depth(self):
        rgb = RGBFrame(np.zeros((4,5,3), np.uint8), {'nested':{'a':1}})
        copied = copy_frame(rgb)
        self.assertFalse(has_depth(copied))
        rgb.metadata['nested']['a'] = 2
        self.assertEqual(copied.metadata['nested']['a'], 1)
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            save_rgbd(directory, copied)

    def test_new_snapshot_roundtrip_preserves_holes_pixels_calibration_and_projection(self):
        source = rgbd_frame()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / '깊이 기록'
            files = save_rgbd(folder, source)
            self.assertEqual(files['frame_file'], 'frame.npz')
            restored = load_rgbd(folder / 'frame.npz')
            np.testing.assert_array_equal(restored.color_bgr, source.color_bgr)
            np.testing.assert_allclose(restored.points_m, source.points_m, equal_nan=True)
            np.testing.assert_allclose(restored.depth_m, source.depth_m, equal_nan=True)
            self.assertTrue(np.isnan(restored.points_m[2,4]).all())
            self.assertEqual(restored.intrinsics, source.intrinsics)
            self.assertEqual(restored.metadata, source.metadata)
            np.testing.assert_allclose(restored.project(np.array([[0.,0.,1.]])), [[14.5,9.5]])
            with self.assertRaises(FileExistsError):
                save_rgbd(folder, source)

    def test_legacy_capture_loads_without_inventing_calibration_or_zero_hole_depth(self):
        source = rgbd_frame()
        source.depth_m[2,4] = 0
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            np.savez_compressed(folder/'frame.npz', color_bgr=source.color_bgr,
                                points_m=source.points_m, depth_m=source.depth_m)
            record = {'schema_version':1, 'position_units':'m', 'coordinate_frame':'color_optical',
                      'camera':source.metadata, 'intrinsics':source.intrinsics}
            (folder/'measurement.json').write_text(json.dumps(record), encoding='utf-8')
            restored = load_rgbd(folder)
            self.assertEqual(restored.depth_m[2,4], 0)
            self.assertTrue(np.isnan(restored.points_m[2,4]).all())
            record['position_units'] = 'mm'
            (folder/'measurement.json').write_text(json.dumps(record), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'metre'):
                load_rgbd(folder)

    def test_misaligned_wrong_units_and_inconsistent_depth_are_rejected(self):
        frame = rgbd_frame()
        frame.depth_m = frame.depth_m[:-1]
        with self.assertRaisesRegex(ValueError, 'match'):
            copy_frame(frame)
        frame = rgbd_frame()
        frame.depth_m[5,5] = 4
        with self.assertRaisesRegex(ValueError, 'equal'):
            copy_frame(frame)
        frame = rgbd_frame()
        frame.metadata['units'] = 'mm'
        with self.assertRaisesRegex(ValueError, 'metres'):
            copy_frame(frame)
        frame = rgbd_frame()
        frame.intrinsics['width'] = 60
        with self.assertRaisesRegex(ValueError, 'intrinsic width'):
            copy_frame(frame)

    def test_nonfinite_partial_xyz_and_mismatched_validity_are_rejected(self):
        for change in ('infinity', 'partial', 'validity'):
            frame = rgbd_frame()
            if change == 'infinity':
                frame.depth_m[1,1] = np.inf
            elif change == 'partial':
                frame.points_m[1,1,0] = np.nan
            else:
                frame.depth_m[2,4] = 1
            with self.assertRaises(ValueError):
                copy_frame(frame)

    def test_changed_archive_fails_provenance_check(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            save_rgbd(folder, rgbd_frame())
            with (folder/'frame.npz').open('ab') as stream:
                stream.write(b'changed')
            with self.assertRaisesRegex(ValueError, 'hash mismatch'):
                load_rgbd(folder)

    def test_missing_calibration_and_object_arrays_are_not_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            np.savez(folder/'frame.npz', color_bgr=np.array([{'untrusted':'object'}], dtype=object))
            with self.assertRaisesRegex(ValueError, 'Missing'):
                load_rgbd(folder)
            source = rgbd_frame()
            np.savez(folder/'frame.npz', color_bgr=np.array([{'untrusted':'object'}], dtype=object),
                     points_m=source.points_m, depth_m=source.depth_m)
            record = {'position_units':'m', 'coordinate_frame':'color_optical',
                      'camera':source.metadata, 'intrinsics':source.intrinsics}
            (folder/'measurement.json').write_text(json.dumps(record), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'Object arrays'):
                load_rgbd(folder)


if __name__ == '__main__':
    unittest.main()

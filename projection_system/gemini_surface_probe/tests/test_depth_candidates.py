from pathlib import Path
import json
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from depth_candidates import measure_candidates


def surface(size=101, slope_x=.2, slope_y=-.1):
    y, x = np.mgrid[:size, :size]
    x = (x - size//2) * .002
    y = (y - size//2) * .002
    return np.stack((x, y, 1 + slope_x*x + slope_y*y), axis=-1)


def body_mask(size=101):
    mask = np.zeros((size, size), np.uint8)
    mask[10:-10, 10:-10] = 255
    return mask


POINTS = {'L': (25, 50), 'C': (50, 50), 'R': (75, 50)}


class DepthCandidateTests(unittest.TestCase):
    def test_exact_xyz_and_camera_facing_normals_on_known_plane(self):
        xyz = surface()
        measured = measure_candidates(xyz, body_mask(), POINTS)
        expected = np.array([.2, -.1, -1.0])
        expected /= np.linalg.norm(expected)
        for name, result in measured.items():
            u, v = POINTS[name]
            self.assertTrue(result.depth_valid)
            self.assertTrue(result.surface_valid)
            self.assertTrue(result.normal_valid, result.reason)
            np.testing.assert_array_equal(result.point_m, xyz[v, u])
            np.testing.assert_allclose(result.normal, expected, atol=1e-9)
            self.assertLess(float(result.normal @ result.point_m), 0)

    def test_invalid_center_is_never_replaced_by_valid_neighbors(self):
        for invalid in ((0, 0, 0), (0, 0, -1), (0, 0, np.nan), (np.inf, 0, 1)):
            xyz = surface()
            xyz[50, 50] = invalid
            measured = measure_candidates(xyz, body_mask(), POINTS)
            result = measured['C']
            self.assertFalse(result.depth_valid)
            self.assertFalse(result.surface_valid)
            self.assertFalse(result.normal_valid)
            self.assertIsNone(result.point_m)
            self.assertIsNone(result.normal)
            self.assertTrue(measured['L'].normal_valid)

    def test_background_inside_filled_handle_hole_is_not_valid_target_surface(self):
        xyz = surface(slope_x=0, slope_y=0)
        # Large enough to give a locally perfect plane by itself, but farther
        # than the real body. RGB segmentation erroneously includes this patch.
        xyz[38:63, 63:88, 2] = 1.55
        result = measure_candidates(xyz, body_mask(), POINTS)['R']
        self.assertTrue(result.depth_valid)
        self.assertAlmostEqual(result.point_m[2], 1.55)
        self.assertFalse(result.surface_valid)
        self.assertFalse(result.normal_valid)
        self.assertIsNone(result.normal)
        self.assertEqual(result.status, 'depth_disconnected')

    def test_bad_center_candidate_does_not_redefine_the_object_depth(self):
        xyz = surface(slope_x=0, slope_y=0)
        xyz[38:63, 38:63, 2] = 1.55
        results = measure_candidates(xyz, body_mask(), POINTS)
        self.assertFalse(results['C'].surface_valid)
        self.assertTrue(results['L'].normal_valid)
        self.assertTrue(results['R'].normal_valid)

    def test_continuous_slanted_surface_is_not_clipped_by_global_depth_band(self):
        xyz = surface(slope_x=1.5, slope_y=0)
        points = {'L': (20, 50), 'C': (50, 50), 'R': (80, 50)}
        self.assertGreater(xyz[50, 80, 2] - xyz[50, 20, 2], .15)
        results = measure_candidates(xyz, body_mask(), points)
        for result in results.values():
            self.assertTrue(result.surface_valid, result.reason)
            self.assertTrue(result.normal_valid, result.reason)

    def test_mask_boundary_cannot_borrow_table_samples_for_normal(self):
        xyz = surface(slope_x=0, slope_y=0)
        result = measure_candidates(xyz, body_mask(), {'R': (88, 50)})['R']
        self.assertTrue(result.depth_valid)
        self.assertTrue(result.surface_valid)
        self.assertFalse(result.normal_valid)
        self.assertIsNone(result.normal)
        self.assertEqual(result.status, 'edge_or_holes')

    def test_small_center_depth_outlier_keeps_xyz_but_rejects_surface_and_normal(self):
        xyz = surface(slope_x=0, slope_y=0)
        xyz[50, 50, 2] += .020  # Connected under 30 mm gate, inconsistent with plane.
        result = measure_candidates(xyz, body_mask(), {'C': (50, 50)})['C']
        self.assertTrue(result.depth_valid)
        self.assertAlmostEqual(result.point_m[2], 1.020)
        self.assertFalse(result.surface_valid)
        self.assertFalse(result.normal_valid)
        self.assertIsNone(result.normal)
        self.assertEqual(result.status, 'center_outlier')

    def test_competing_depth_regions_are_explicitly_ambiguous(self):
        xyz = surface(slope_x=0, slope_y=0)
        mask = body_mask()
        mask[:, 50] = 0  # equal-area disconnected regions with different depths
        xyz[:, 51:, 2] = 1.5
        results = measure_candidates(xyz, mask, {'L': (25, 50), 'R': (75, 50)})
        for result in results.values():
            self.assertTrue(result.depth_valid)
            self.assertFalse(result.surface_valid)
            self.assertFalse(result.normal_valid)
            self.assertEqual(result.status, 'ambiguous_object_depth')

    def test_too_sparse_object_depth_does_not_make_a_normal(self):
        xyz = np.full((101, 101, 3), np.nan)
        xyz[45:56, 45:56] = surface()[45:56, 45:56]
        result = measure_candidates(xyz, body_mask(), {'C': (50, 50)})['C']
        self.assertTrue(result.depth_valid)
        self.assertFalse(result.surface_valid)
        self.assertFalse(result.normal_valid)
        self.assertEqual(result.status, 'insufficient_object_depth')

    def test_export_is_finite_and_inputs_are_not_changed(self):
        xyz, mask = surface(), body_mask()
        xyz_before, mask_before = xyz.copy(), mask.copy()
        result = measure_candidates(xyz, mask, POINTS)['C']
        data = json.loads(json.dumps(result.to_dict(), allow_nan=False))
        self.assertTrue(data['exact_pixel_sample'])
        self.assertFalse(data['neighbor_depth_substitution'])
        self.assertEqual(data['units'], 'metres')
        np.testing.assert_array_equal(xyz, xyz_before)
        np.testing.assert_array_equal(mask, mask_before)

    def test_outside_target_and_image_are_separate_from_missing_depth(self):
        results = measure_candidates(surface(), body_mask(), {'outside_mask': (3, 3), 'outside_image': (-1, 50)})
        self.assertTrue(results['outside_mask'].depth_valid)
        self.assertFalse(results['outside_mask'].surface_valid)
        self.assertEqual(results['outside_mask'].status, 'outside_target')
        self.assertFalse(results['outside_image'].depth_valid)
        self.assertEqual(results['outside_image'].status, 'outside_image')

    def test_misalignment_and_invalid_configuration_fail_explicitly(self):
        with self.assertRaises(ValueError):
            measure_candidates(surface(), np.ones((50, 50)), POINTS)
        with self.assertRaises(ValueError):
            measure_candidates(surface(), body_mask(), {'C': (50.5, 50)})
        with self.assertRaises(ValueError):
            measure_candidates(surface(), body_mask(), POINTS, radius_px=0)
        with self.assertRaises(ValueError):
            measure_candidates(surface(), body_mask(), POINTS, max_depth_jump_m=np.nan)
        self.assertEqual(measure_candidates(surface(), body_mask(), {}), {})


if __name__ == '__main__':
    unittest.main()

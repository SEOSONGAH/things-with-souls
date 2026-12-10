import json
import unittest

import numpy as np

from gemini_surface_probe.geometry import estimate_surface


def plane_image(size=61, slope_x=0.2, slope_y=-0.1, noise=0.0):
    """Synthetic organized XYZ, independent of the estimator's construction."""
    y, x = np.mgrid[:size, :size]
    x = (x - size // 2) * 0.0015
    y = (y - size // 2) * 0.0015
    z = 1.0 + slope_x * x + slope_y * y
    if noise:
        z = z + np.random.default_rng(27).normal(0.0, noise, z.shape)
    return np.stack((x, y, z), axis=2)


class SurfaceGeometryTests(unittest.TestCase):
    def test_known_tilted_plane_normal_and_exact_clicked_position(self):
        points = plane_image()
        estimate = estimate_surface(points, (30, 30))
        expected = np.array([0.2, -0.1, -1.0])
        expected /= np.linalg.norm(expected)
        self.assertTrue(estimate.valid, estimate.reason)
        np.testing.assert_allclose(estimate.normal, expected, atol=1e-10)
        np.testing.assert_array_equal(estimate.point_m, points[30, 30])
        self.assertLess(float(estimate.normal @ estimate.point_m), 0)
        self.assertAlmostEqual(estimate.rms_m, 0.0, places=10)
        self.assertEqual(estimate.patch_bounds, (18, 18, 43, 43))
        self.assertEqual(estimate.inlier_count, 25 * 25)

    def test_depth_noise_and_sparse_outliers_do_not_rotate_plane(self):
        points = plane_image(noise=0.0004)
        patch = points[18:43, 18:43]
        patch[::4, ::4, 2] += 0.020
        estimate = estimate_surface(points, (30, 30))
        # The chosen pixel is an outlier above; it must not be silently snapped.
        self.assertFalse(estimate.valid)
        self.assertEqual(estimate.status, "center_outlier")
        points[30, 30] = (0, 0, 1)
        estimate = estimate_surface(points, (30, 30))
        self.assertTrue(estimate.valid, estimate.reason)
        expected = np.array([0.2, -0.1, -1])
        expected /= np.linalg.norm(expected)
        self.assertGreater(float(estimate.normal @ expected), np.cos(np.deg2rad(1)))
        self.assertLess(estimate.inlier_ratio, 1)
        self.assertLess(estimate.rms_m, 0.001)

    def test_invalid_center_is_not_replaced_by_neighbors(self):
        for invalid in ((0, 0, 0), (0, 0, np.nan), (0, 0, -1)):
            points = plane_image()
            points[30, 30] = invalid
            estimate = estimate_surface(points, (30, 30))
            self.assertFalse(estimate.valid)
            self.assertEqual(estimate.status, "invalid_depth")
            self.assertIsNone(estimate.point_m)
            self.assertIsNone(estimate.normal)

    def test_depth_boundary_is_rejected(self):
        points = plane_image(slope_x=0, slope_y=0)
        points[:, 31:, 2] += 0.25
        estimate = estimate_surface(points, (30, 30))
        self.assertFalse(estimate.valid)
        self.assertEqual(estimate.status, "edge_or_holes")
        np.testing.assert_array_equal(estimate.point_m, [0, 0, 1])

    def test_competing_close_surfaces_are_not_given_confident_normal(self):
        points = plane_image(slope_x=0, slope_y=0)
        points[:, 31:, 2] += 0.025  # Within the depth gate, but two planes.
        estimate = estimate_surface(points, (30, 30), max_residual_m=0.002)
        self.assertFalse(estimate.valid)
        self.assertIn(estimate.status, ("mixed_surface", "not_planar"))

    def test_degenerate_collinear_xyz_is_rejected(self):
        points = plane_image(slope_x=0, slope_y=0)
        points[..., 1] = 0
        estimate = estimate_surface(points, (30, 30))
        self.assertFalse(estimate.valid)
        self.assertEqual(estimate.status, "degenerate_patch")

    def test_missing_patch_is_rejected(self):
        points = np.zeros((61, 61, 3))
        points[29:32, 29:32] = plane_image()[29:32, 29:32]
        estimate = estimate_surface(points, (30, 30))
        self.assertFalse(estimate.valid)
        self.assertEqual(estimate.status, "too_few_points")

    def test_normal_at_image_edge_uses_clipped_bounds(self):
        estimate = estimate_surface(plane_image(), (2, 2))
        self.assertTrue(estimate.valid, estimate.reason)
        self.assertEqual(estimate.patch_bounds, (0, 0, 15, 15))
        self.assertTrue(np.all(estimate.inlier_pixels >= 0))

    def test_json_export_is_finite_and_serializable(self):
        estimate = estimate_surface(plane_image(noise=0.0003), (30, 30))
        record = json.loads(json.dumps(estimate.to_dict(), allow_nan=False))
        self.assertTrue(record["valid"])
        self.assertEqual(record["normal_orientation"], "toward_camera")
        self.assertEqual(record["pixel"], [30, 30])

    def test_out_of_bounds_click_and_parameter_validation(self):
        points = plane_image()
        self.assertEqual(estimate_surface(points, (-1, 30)).status, "outside_image")
        with self.assertRaises(ValueError):
            estimate_surface(points, (30, 30), radius_px=0)
        with self.assertRaises(ValueError):
            estimate_surface(points, (30, 30), max_residual_m=float("nan"))
        with self.assertRaises(ValueError):
            estimate_surface(points[..., 0], (30, 30))


if __name__ == "__main__":
    unittest.main()

import json
import unittest

import cv2
import numpy as np

from gemini_surface_probe.rgb_target import GrabCutSession, candidates_from_mask, segment_object


class CandidateGeometryTests(unittest.TestCase):
    def test_rectangle_candidates_are_ordered_inside_and_on_same_row(self):
        mask = np.zeros((180, 240), np.uint8)
        mask[30:150, 60:180] = 255
        result = candidates_from_mask(mask)
        self.assertTrue(result.valid, result.reason)
        points = [result.candidates[name] for name in ("L", "C", "R")]
        self.assertEqual(len({p[1] for p in points}), 1)
        self.assertLess(points[0][0], points[1][0])
        self.assertLess(points[1][0], points[2][0])
        self.assertAlmostEqual(points[1][0], 119.5, delta=1)
        for x, y in points:
            self.assertEqual(mask[y, x], 255)
        self.assertGreaterEqual(min(result.metrics["boundary_margin_px"].values()), 3)
        json.dumps(result.to_dict(), allow_nan=False)

    def test_handle_hole_is_preserved_and_candidates_stay_on_main_body(self):
        mask = np.zeros((180, 240), np.uint8)
        mask[25:155, 105:180] = 255  # main body
        cv2.rectangle(mask, (50, 50), (115, 125), 255, 12)  # attached handle
        result = candidates_from_mask(mask)
        self.assertTrue(result.valid, result.reason)
        self.assertGreater(len(result.holes), 0)
        self.assertEqual(result.mask[90, 75], 0)
        self.assertTrue(all(105 <= u < 180 for u, v in result.candidates.values()))

    def test_ring_does_not_put_center_in_hole_or_choose_arbitrary_side(self):
        mask = np.zeros((180, 180), np.uint8)
        cv2.circle(mask, (90, 90), 65, 255, -1)
        cv2.circle(mask, (90, 90), 40, 0, -1)
        result = candidates_from_mask(mask)
        self.assertFalse(result.valid)
        self.assertEqual(result.status, "ambiguous_row")
        self.assertEqual(result.candidates, {})

    def test_concave_shape_can_use_a_different_requested_row(self):
        mask = np.zeros((180, 180), np.uint8)
        mask[20:160, 30:150] = 255
        mask[20:125, 60:120] = 0
        middle = candidates_from_mask(mask)
        lower = candidates_from_mask(mask, row_fraction=0.9)
        self.assertFalse(middle.valid)
        self.assertTrue(lower.valid, lower.reason)
        for x, y in lower.candidates.values():
            self.assertEqual(mask[y, x], 255)

    def test_thin_or_empty_masks_do_not_fabricate_three_points(self):
        thin = np.zeros((100, 100), np.uint8)
        thin[10:90, 48:52] = 255
        for mask in (thin, np.zeros_like(thin)):
            result = candidates_from_mask(mask)
            self.assertFalse(result.valid)
            self.assertFalse(result.candidates)

    def test_inset_changes_left_and_right_without_moving_center(self):
        mask = np.zeros((120, 200), np.uint8)
        mask[20:100, 20:180] = 255
        near_edge = candidates_from_mask(mask, edge_inset=0.1)
        inward = candidates_from_mask(mask, edge_inset=0.3)
        self.assertEqual(near_edge.candidates["C"], inward.candidates["C"])
        self.assertLess(near_edge.candidates["L"][0], inward.candidates["L"][0])
        self.assertGreater(near_edge.candidates["R"][0], inward.candidates["R"][0])

    def test_bad_parameters_are_rejected(self):
        with self.assertRaises(ValueError):
            candidates_from_mask(np.zeros((10, 10, 3), np.uint8))
        with self.assertRaises(ValueError):
            candidates_from_mask(np.ones((10, 10), np.uint8), edge_inset=0.5)
        with self.assertRaises(ValueError):
            candidates_from_mask(np.ones((10, 10), np.uint8), row_fraction=1)


class RGBSegmentationTests(unittest.TestCase):
    @staticmethod
    def scene():
        image = np.full((180, 240, 3), (30, 60, 30), np.uint8)
        image[30:150, 80:170] = (170, 180, 220)
        return image

    def test_rgb_rectangle_segmentation_finds_foreground_without_depth(self):
        image = self.scene()
        result = segment_object(image, (60, 15, 130, 150), iterations=3)
        self.assertTrue(result.valid, result.reason)
        self.assertEqual(result.mask[90, 125], 255)
        self.assertEqual(result.mask[90, 65], 0)
        self.assertTrue(result.contours)
        self.assertTrue(result.to_dict()["segmentation_review_required"])

    def test_manual_foreground_and_background_strokes_are_preserved(self):
        session = GrabCutSession(self.scene(), (60, 15, 130, 150))
        session.refine()
        session.mark_stroke([(110, 60), (110, 110)], foreground=True, radius=3)
        session.mark_stroke([(155, 55), (155, 120)], foreground=False, radius=3)
        result = session.refine()
        self.assertEqual(result.mask[90, 110], 255)
        self.assertEqual(result.mask[90, 155], 0)
        self.assertGreater(result.metrics["foreground_stroke_pixels"], 0)
        self.assertGreater(result.metrics["background_stroke_pixels"], 0)

    def test_candidate_recomputation_preserves_segmentation_diagnostics(self):
        image = self.scene()
        image[40:65, 190:210] = image[60, 120]
        # The rectangle clips the main object's left side and also contains a
        # smaller separate foreground object: both warnings must survive J/K/[].
        session = GrabCutSession(image, (90, 15, 130, 150))
        session.mark_stroke([(120, 60)], foreground=True, radius=3)
        session.mark_stroke([(200, 50)], foreground=True, radius=3)
        session.mark_stroke([(180, 100)], foreground=False, radius=3)
        first = session.refine()
        self.assertTrue(first.valid, first.reason)
        self.assertTrue(any("Extra foreground" in warning for warning in first.warnings))
        self.assertTrue(any("selection rectangle" in warning for warning in first.warnings))
        before = {key: first.metrics[key] for key in
                  ("grabcut_component_count", "foreground_stroke_pixels", "background_stroke_pixels")}
        changed = session.result(row_fraction=0.6, edge_inset=0.25)
        self.assertTrue(changed.valid, changed.reason)
        self.assertNotEqual(first.candidates, changed.candidates)
        self.assertTrue(set(first.warnings).issubset(changed.warnings))
        for key, value in before.items():
            self.assertEqual(changed.metrics[key], value)
        repeated = session.result(row_fraction=0.6, edge_inset=0.25)
        self.assertEqual(repeated.warnings, changed.warnings)  # no accumulation

    def test_failed_refinement_clears_old_diagnostics_and_stays_failed_on_recompute(self):
        session = GrabCutSession(self.scene(), (90, 15, 100, 150))
        session.mark_stroke([(120, 60)], foreground=True, radius=3)
        first = session.refine()
        self.assertTrue(first.valid, first.reason)
        self.assertGreater(first.metrics["foreground_stroke_pixels"], 0)
        self.assertTrue(first.warnings)
        # A user marking the whole selected region as background leaves no
        # foreground sample. Prior candidates and success diagnostics are stale.
        session.mark_stroke([(140, 90)], foreground=False, radius=300)
        failed = session.refine()
        self.assertEqual(failed.status, "no_samples")
        adjusted = session.result(row_fraction=0.7, edge_inset=0.25)
        self.assertEqual(adjusted.status, "no_samples")
        self.assertFalse(adjusted.valid)
        self.assertFalse(adjusted.candidates)
        self.assertFalse(adjusted.warnings)
        self.assertNotIn("grabcut_component_count", adjusted.metrics)
        self.assertNotIn("foreground_stroke_pixels", adjusted.metrics)

    def test_same_color_scene_reports_no_object_instead_of_rectangle(self):
        image = np.full((120, 160, 3), 90, np.uint8)
        result = segment_object(image, (30, 20, 100, 80))
        self.assertFalse(result.valid)
        self.assertFalse(result.candidates)

    def test_correction_masks_are_validated(self):
        with self.assertRaises(ValueError):
            segment_object(self.scene(), (60, 15, 130, 150), foreground_mask=np.ones((10, 10)))
        with self.assertRaises(ValueError):
            GrabCutSession(self.scene(), (500, 500, 10, 10))


if __name__ == "__main__":
    unittest.main()

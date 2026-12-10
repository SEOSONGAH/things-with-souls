from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mask_refinement import refine_mask


class MaskRefinementTests(unittest.TestCase):
    def setUp(self):
        self.image = np.full((100, 100, 3), 80, dtype=np.uint8)
        self.mask = np.zeros((100, 100), dtype=np.uint8)
        self.mask[10:90, 10:90] = 255

    def test_automatic_rgb_separates_off_center_handle_opening(self):
        image = np.full((140, 160, 3), (180, 50, 30), dtype=np.uint8)
        raw = np.zeros(image.shape[:2], dtype=np.uint8)
        raw[10:130, 60:130] = 255
        raw[30:110, 20:70] = 255
        image[raw > 0] = (20, 210, 130)
        image[43:97, 32:57] = (180, 50, 30)
        result, meta = refine_mask(image, raw)
        self.assertEqual(result[70, 40], 0)
        self.assertEqual(result[70, 100], 255)
        self.assertEqual(result[35, 25], 255)
        self.assertTrue(meta["applied"])
        self.assertFalse(meta["validated"])
        self.assertFalse(meta["manual_roi_used"])
        self.assertFalse(meta["depth_used"])
        np.testing.assert_array_equal(raw[43:97, 32:57], 255)
        repeated, _ = refine_mask(image, raw)
        np.testing.assert_array_equal(repeated, result)

    def test_outer_silhouette_preserved_while_enclosed_hole_removed(self):
        def classify(_image, labels, *_args):
            labels[10:18, 10:90] = cv2.GC_BGD
            labels[35:45, 23:33] = cv2.GC_BGD
        with patch("mask_refinement.cv2.grabCut", side_effect=classify):
            result, meta = refine_mask(self.image, self.mask)
        np.testing.assert_array_equal(result[10:18, 10:90], 255)
        np.testing.assert_array_equal(result[35:45, 23:33], 0)
        self.assertEqual(meta["removed_area_px"], 100)
        self.assertEqual(meta["status"], "applied_unvalidated")
        self.assertTrue(meta["visual_review_required"])

    def test_excessive_interior_removal_keeps_original(self):
        def classify(_image, labels, *_args):
            labels[15:85, 15:85] = cv2.GC_BGD
        with patch("mask_refinement.cv2.grabCut", side_effect=classify):
            result, meta = refine_mask(self.image, self.mask)
        np.testing.assert_array_equal(result, self.mask)
        self.assertEqual(meta["status"], "rejected_large_change")
        self.assertFalse(meta["applied"])

    def test_grabcut_failure_retains_mask_and_reports_unvalidated(self):
        with patch("mask_refinement.cv2.grabCut", side_effect=cv2.error("test failure")):
            result, meta = refine_mask(self.image, self.mask)
        np.testing.assert_array_equal(result, self.mask)
        self.assertEqual(meta["status"], "failed_grabcut")
        self.assertFalse(meta["validated"])

    def test_existing_holes_are_not_filled_and_output_is_owned(self):
        self.mask[30:40, 30:40] = 0
        with patch("mask_refinement.cv2.grabCut"):
            result, meta = refine_mask(self.image, self.mask)
        np.testing.assert_array_equal(result, self.mask)
        self.assertEqual(meta["status"], "unchanged")
        result[:] = 0
        self.assertGreater(np.count_nonzero(self.mask), 0)

    def test_empty_and_no_background_masks_skip_inference(self):
        for mask, status in ((np.zeros_like(self.mask), "skipped_small_mask"),
                             (np.full_like(self.mask, 255), "skipped_no_background")):
            with self.subTest(status=status), patch("mask_refinement.cv2.grabCut") as inference:
                result, meta = refine_mask(self.image, mask)
                inference.assert_not_called()
                np.testing.assert_array_equal(result, mask)
                self.assertEqual(meta["status"], status)

    def test_inputs_require_aligned_rgb_and_mask(self):
        with self.assertRaises(ValueError):
            refine_mask(self.image, self.mask[:50])
        with self.assertRaises(ValueError):
            refine_mask(self.image.astype(np.float32), self.mask)


if __name__ == "__main__":
    unittest.main()

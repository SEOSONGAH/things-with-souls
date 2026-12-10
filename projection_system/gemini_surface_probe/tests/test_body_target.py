from pathlib import Path
import sys
import unittest
import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from body_target import body_from_mask
from rgb_target import candidates_from_mask


def tumbler(side='right', hole=False, slope=0.0):
    mask = np.zeros((320, 400), np.uint8)
    body = np.zeros_like(mask)
    for y in range(40, 281):
        center = 175 + slope * (y - 160)
        half = 43 - max(0, y - 200) * .09
        body[y, int(np.ceil(center-half)):int(np.floor(center+half))+1] = 255
        mask[y] = body[y]
        if 80 <= y <= 200 and side:
            x0, x1 = (center+half-5, center+half+40) if side == 'right' else (center-half-40, center-half+5)
            mask[y, int(x0):int(x1)+1] = 255
            if hole and 92 <= y <= 187:
                a, b = (center+half+4, center+half+30) if side == 'right' else (center-half-30, center-half-4)
                mask[y, int(a):int(b)+1] = 0
    return mask, body


class BodyTargetTests(unittest.TestCase):
    def test_both_handle_sides_and_filled_holes_use_same_body_edges(self):
        for side in ('left', 'right'):
            outputs = []
            for hole in (False, True):
                mask, expected = tumbler(side, hole)
                body = body_from_mask(mask)
                self.assertTrue(body.valid, body.reason)
                self.assertEqual(body.metrics['handle_side'], side)
                target = candidates_from_mask(body.mask)
                self.assertTrue(target.valid)
                for u, v in target.candidates.values():
                    self.assertEqual(expected[v, u], 255)
                self.assertTrue(np.all(body.mask[mask == 0] == 0))
                outputs.append(target.candidates)
            self.assertEqual(outputs[0], outputs[1])

    def test_body_boundary_not_just_eroded_center(self):
        mask, expected = tumbler()
        result = body_from_mask(mask)
        self.assertTrue(result.valid)
        np.testing.assert_array_equal(result.mask[160], expected[160])
        target = candidates_from_mask(result.mask)
        self.assertEqual(target.metrics['body_span_x'], [132, 218])

    def test_handleless_tapered_tumbler_is_preserved(self):
        mask, expected = tumbler(side=None)
        result = body_from_mask(mask)
        self.assertTrue(result.valid, result.reason)
        self.assertGreater(np.count_nonzero(result.mask) / np.count_nonzero(expected), .98)

    def test_moderate_tilt_tracks_body_axis(self):
        mask, expected = tumbler(side='left', hole=False, slope=.22)
        result = body_from_mask(mask)
        self.assertTrue(result.valid, result.reason)
        for u, v in candidates_from_mask(result.mask).candidates.values():
            self.assertEqual(expected[v, u], 255)
        self.assertAlmostEqual(result.metrics['axis_slope_dx_dy'], .22, delta=.02)

    def test_straw_does_not_move_body_mid_height(self):
        mask, _ = tumbler()
        mask[15:40, 173:178] = 255
        result = body_from_mask(mask)
        self.assertTrue(result.valid, result.reason)
        self.assertEqual(np.flatnonzero(result.mask.any(axis=1))[0], 40)
        self.assertEqual(candidates_from_mask(result.mask).candidates['C'][1], 160)

    def test_clipped_strongly_tilted_and_empty_shapes_are_rejected(self):
        mask, _ = tumbler()
        mask[:41, 160:190] = 255
        self.assertEqual(body_from_mask(mask).status, 'clipped_body')
        mask, _ = tumbler(slope=.6)
        self.assertFalse(body_from_mask(mask).valid)
        self.assertFalse(body_from_mask(np.zeros((40, 40), np.uint8)).valid)

    def test_large_hole_through_body_is_not_filled(self):
        mask, _ = tumbler(side=None)
        mask[90:210, 155:195] = 0
        result = body_from_mask(mask)
        self.assertFalse(result.valid)
        self.assertEqual(result.status, 'hollow_or_occluded_body')

    def test_bilateral_protrusions_are_not_a_symmetric_wide_body(self):
        mask, _ = tumbler()
        mask[80:201, 90:140] = 255
        self.assertFalse(body_from_mask(mask).valid)

    def test_handle_reaching_rim_does_not_bias_candidates_into_handle(self):
        for side in ('left', 'right'):
            mask, _ = tumbler(side=None)
            if side == 'right':
                mask[40:201, 213:259] = 255
            else:
                mask[40:201, 92:138] = 255
            result = body_from_mask(mask)
            self.assertFalse(result.valid)
            self.assertEqual(result.status, 'ambiguous_rim_axis')
            for inset in (.05, .15):
                target = candidates_from_mask(result.mask, edge_inset=inset)
                self.assertFalse(target.valid)
                self.assertEqual(target.candidates, {})

    def test_small_and_short_masks_fail_without_full_mask_fallback(self):
        mask = np.zeros((100, 100), np.uint8)
        mask[30:60, 20:80] = 255
        result = body_from_mask(mask)
        self.assertFalse(result.valid)
        self.assertFalse(result.mask.any())

    def test_metadata_is_serializable_and_input_untouched(self):
        import json
        mask, _ = tumbler()
        before = mask.copy()
        result = body_from_mask(mask)
        json.dumps(result.to_dict(), allow_nan=False)
        np.testing.assert_array_equal(mask, before)


if __name__ == '__main__':
    unittest.main()

from pathlib import Path
import json
import sys
import tempfile
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from manual_rgb import RGBProbeUI, parse_args
from rgb_demo import make_rgb_demo


class RGBAppTests(unittest.TestCase):
    def ui(self, output='unused', select=True):
        ui = RGBProbeUI(parse_args(['--demo', '--output', str(output), '--view-width', '320']))
        frame, roi = make_rgb_demo()
        ui.set_frame(frame)
        if select:
            ui.select_rect(roi)
        ui.render()
        return ui

    def test_reverse_drag_freezes_rgb_and_uses_original_pixel_coordinates(self):
        ui = self.ui(select=False)
        ui.mouse(cv2.EVENT_LBUTTONDOWN, 210, 190, 0, None)
        self.assertTrue(ui.frozen)
        ui.mouse(cv2.EVENT_MOUSEMOVE, 107, 52, cv2.EVENT_FLAG_LBUTTON, None)
        ui.mouse(cv2.EVENT_LBUTTONUP, 107, 52, 0, None)
        self.assertTrue(ui.result.valid, ui.result.reason)
        self.assertEqual(ui.result.rect, (214, 104, 207, 277))
        self.assertEqual(len({point[1] for point in ui.result.candidates.values()}), 1)
        for u, v in ui.result.candidates.values():
            self.assertEqual(ui.result.mask[v, u], 255)

    def test_saved_trial_is_rgb_only_with_selected_candidate_and_mask(self):
        with tempfile.TemporaryDirectory() as directory:
            ui = self.ui(Path(directory) / '실험 기록')
            ui.handle_key(ord('3'))
            target = ui.save()
            record = json.loads((target / 'candidates.json').read_text(encoding='utf-8'))
            self.assertFalse(record['depth_used'])
            self.assertEqual(record['selected_candidate'], 'R')
            self.assertEqual(record['selected_pixel_uv'], list(ui.result.candidates['R']))
            self.assertEqual(record['coordinate_frame'], 'rgb_image_pixels')
            self.assertFalse((target / 'frame.npz').exists())
            mask = cv2.imdecode(np.fromfile(target / 'mask.png', np.uint8), cv2.IMREAD_GRAYSCALE)
            np.testing.assert_array_equal(mask, ui.result.mask)

    def test_strokes_outside_roi_are_not_displayed_or_exported_as_applied(self):
        ui = self.ui()
        ui.mode = 'fg'
        ui.paint((100, 100), (110, 100))
        self.assertFalse(ui.dirty)
        self.assertEqual(np.count_nonzero(ui.foreground_marks), 0)
        np.testing.assert_array_equal(ui.foreground_marks, ui.session.foreground_mask)

    def test_pending_edit_blocks_save_and_mask_matches_applied_strokes(self):
        with tempfile.TemporaryDirectory() as directory:
            ui = self.ui(directory)
            ui.mode = 'bg'
            ui.paint((260, 210), (260, 250))
            self.assertTrue(ui.dirty)
            self.assertIsNone(ui.save())
            np.testing.assert_array_equal(ui.background_marks, ui.session.background_mask)
            ui.refine()
            self.assertFalse(ui.dirty)
            self.assertTrue(ui.result.valid)
            self.assertEqual(ui.result.mask[230, 260], 0)

    def test_resume_invalidates_frozen_target_for_new_scene(self):
        ui = self.ui()
        ui.resume()
        self.assertFalse(ui.frozen)
        self.assertIsNone(ui.result)
        self.assertIsNone(ui.session)
        self.assertEqual(ui.mode, 'box')

    def test_inset_changes_positions_without_changing_segmentation(self):
        ui = self.ui()
        before_mask = ui.result.mask.copy()
        left_before = ui.result.candidates['L'][0]
        ui.handle_key(ord(']'))
        self.assertGreater(ui.result.candidates['L'][0], left_before)
        np.testing.assert_array_equal(ui.result.mask, before_mask)


if __name__ == '__main__':
    unittest.main()

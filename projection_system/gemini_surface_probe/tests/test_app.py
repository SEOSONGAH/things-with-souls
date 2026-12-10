"""Integration checks for clicks, frozen data, and portable measurement exports."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from depth_probe import ProbeUI, parse_args
from demo import make_demo_frame


class ProbeAppTests(unittest.TestCase):
    def make_ui(self, output):
        ui = ProbeUI(parse_args(["--demo", "--output", str(output), "--view-width", "320"]))
        ui.set_frame(make_demo_frame())
        return ui

    def test_scaled_mouse_click_maps_to_same_frozen_xyz(self):
        ui = self.make_ui("unused")
        ui.render()
        ui.mouse(cv2.EVENT_LBUTTONDOWN, 85, 140, 0, None)
        self.assertEqual(ui.pixel, (170, 280))
        self.assertTrue(ui.frozen)
        self.assertTrue(ui.estimate.valid)
        np.testing.assert_array_equal(ui.estimate.point_m, ui.frame.points_m[280, 170])
        ui.resume()
        self.assertFalse(ui.frozen)
        self.assertIsNone(ui.estimate)
        self.assertIsNone(ui.pixel)

    def test_save_reloads_matching_frame_coordinates_and_unicode_paths(self):
        with tempfile.TemporaryDirectory() as temporary:
            ui = self.make_ui(Path(temporary) / "측정 결과")
            ui.select_pixel((170, 280))
            target = ui.save()
            record = json.loads((target / "measurement.json").read_text(encoding="utf-8"))
            with np.load(target / "frame.npz", allow_pickle=False) as data:
                u, v = record["pixel_uv"]
                np.testing.assert_array_equal(record["measurement"]["point_m"], data["points_m"][v, u])
                self.assertEqual(data["color_bgr"].shape[:2], data["points_m"].shape[:2])
            self.assertEqual(record["camera"]["source"], "synthetic_demo")
            for name in ("color.png", "overlay.png"):
                pixels = cv2.imdecode(np.fromfile(target / name, np.uint8), cv2.IMREAD_COLOR)
                self.assertIsNotNone(pixels)

    def test_invalid_depth_can_be_saved_without_inventing_a_normal(self):
        with tempfile.TemporaryDirectory() as temporary:
            ui = self.make_ui(temporary)
            ui.select_pixel((166, 206))
            self.assertFalse(ui.estimate.valid)
            self.assertIsNone(ui.estimate.point_m)
            target = ui.save()
            record = json.loads((target / "measurement.json").read_text(encoding="utf-8"))
            self.assertIsNone(record["measurement"]["normal"])
            self.assertEqual(record["measurement"]["status"], "invalid_depth")

    def test_cylinder_normal_changes_between_surface_points(self):
        ui = self.make_ui("unused")
        ui.select_pixel((420, 240))
        first = ui.estimate
        ui.select_pixel((465, 240))
        second = ui.estimate
        self.assertTrue(first.valid, first.reason)
        self.assertTrue(second.valid, second.reason)
        self.assertGreater(np.degrees(np.arccos(np.clip(first.normal @ second.normal, -1, 1))), 10)


if __name__ == "__main__":
    unittest.main()

"""Automatic detection UI behavior, without camera access or neural weights."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from auto_segment import DetectedObject
from rgb_camera import RGBFrame


IMAGE_SHAPE = (480, 640, 3)


def object_detection(box, name="cup", class_id=41, confidence=0.9):
    x0, y0, x1, y1 = box
    mask = np.zeros(IMAGE_SHAPE[:2], np.uint8)
    mask[y0:y1, x0:x1] = 255
    return DetectedObject(mask, tuple(box), class_id, name, confidence)


def handled_cup(side="right", hole=False):
    """Known body geometry with a shorter handle; no camera/model assumptions."""
    detection = object_detection((270, 120, 370, 360))
    x0, x1 = (370, 415) if side == "right" else (225, 270)
    detection.mask[160:280, x0:x1] = 255
    if hole:
        detection.mask[175:265, x0 + 8:x1 - 8] = 0
    detection.bbox_xyxy = (min(270, x0), 120, max(370, x1), 360)
    return detection


def frame(value=75, index=1):
    return RGBFrame(np.full(IMAGE_SHAPE, value, np.uint8), {
        "source": "test_rgb_frame", "depth_used": False,
        "enabled_streams": ["color"], "color_frame_index": index,
    })


class FakeSegmenter:
    def __init__(self, predictions):
        self.predictions = list(predictions)
        self.calls = 0
        self.model_info = {
            "model_path": "test-local-seg.pt", "task": "instance_segmentation",
            "device": "cpu", "inference_location": "local", "depth_used": False,
        }
        self.last_inference_ms = 8.0

    def predict(self, image):
        self.calls += 1
        if not self.predictions:
            raise AssertionError("Unexpected extra inference")
        return self.predictions.pop(0)


class AutoAimUITests(unittest.TestCase):
    def make_ui(self, predictions, output="unused"):
        args = parse_args(["--headless", "--view-width", "320", "--output", str(output)])
        detector = FakeSegmenter(predictions)
        return AutoAimUI(args, detector), detector

    def test_automatic_candidates_need_no_rectangle_or_click(self):
        detections = [object_detection((100, 120, 220, 360)),
                      object_detection((420, 120, 540, 360), "book", 73, 0.8)]
        ui, detector = self.make_ui([detections])
        ui.analyze(frame())
        self.assertEqual(detector.calls, 1)
        self.assertEqual(len(ui.objects), 2)
        self.assertIsNotNone(ui.selected_id)
        self.assertTrue(ui.target.valid)
        self.assertEqual(len(ui.targets), 2)
        for target in ui.targets.values():
            self.assertTrue(target.valid, target.reason)
            self.assertEqual(set(target.candidates), {"L", "C", "R"})
            self.assertEqual(len({pixel[1] for pixel in target.candidates.values()}), 1)
            for u, v in target.candidates.values():
                self.assertEqual(target.mask[v, u], 255)

    def test_no_detections_clears_previous_object_and_aiming_candidates(self):
        ui, _ = self.make_ui([[object_detection((270, 120, 370, 360))], []])
        ui.analyze(frame(index=1))
        self.assertIsNotNone(ui.selected_id)
        ui.analyze(frame(value=90, index=2))
        self.assertEqual(ui.objects, [])
        self.assertEqual(ui.targets, {})
        self.assertIsNone(ui.selected_id)
        self.assertIsNone(ui.target)

    def test_filled_handle_on_either_side_is_excluded_from_body_candidates(self):
        for side in ("left", "right"):
            with self.subTest(side=side):
                detection = handled_cup(side)
                ui, _ = self.make_ui([[detection]])
                ui.analyze(frame())
                self.assertTrue(ui.target.valid, ui.target.reason)
                self.assertTrue(ui.body_regions[ui.selected_id].valid)
                for u, v in ui.target.candidates.values():
                    self.assertGreaterEqual(u, 270)
                    self.assertLess(u, 370)
                    self.assertGreaterEqual(v, 230)
                    self.assertLessEqual(v, 250)
                self.assertAlmostEqual(ui.target.candidates["C"][0], 319.5, delta=2)
                self.assertAlmostEqual(ui.target.candidates["L"][0], 285, delta=3)
                self.assertAlmostEqual(ui.target.candidates["R"][0], 354, delta=3)
                handle_x = 240 if side == "left" else 395
                self.assertEqual(detection.mask[240, handle_x], 255)
                self.assertEqual(ui.target.mask[240, handle_x], 0)

    def test_body_candidates_do_not_depend_on_handle_hole_being_recognized(self):
        candidates = []
        for hole in (False, True):
            ui, _ = self.make_ui([[handled_cup("right", hole=hole)]])
            ui.analyze(frame())
            self.assertTrue(ui.target.valid, ui.target.reason)
            candidates.append(ui.target.candidates)
        self.assertEqual(candidates[0], candidates[1])

    def test_other_object_classes_keep_their_full_silhouette(self):
        detection = handled_cup("right")
        detection.class_name, detection.class_id = "book", 73
        ui, _ = self.make_ui([[detection]])
        ui.analyze(frame())
        self.assertTrue(ui.target.valid)
        self.assertNotIn(ui.selected_id, ui.body_regions)
        self.assertEqual(ui.target.mask[240, 395], 255)
        self.assertGreater(ui.target.candidates["R"][0], 370)

    def test_body_mode_can_be_forced_on_misclassified_tumbler_without_a_rectangle(self):
        detection = handled_cup("right")
        detection.class_name, detection.class_id = "toilet", 61
        ui, _ = self.make_ui([[detection]])
        ui.analyze(frame())
        selected_id = ui.selected_id
        self.assertGreater(ui.target.candidates["R"][0], 370)
        ui.handle_key(ord("t"))
        self.assertEqual(ui.selected_id, selected_id)
        self.assertIn(selected_id, ui.forced_body_ids)
        self.assertTrue(ui.frozen)
        self.assertTrue(ui.body_regions[selected_id].valid)
        self.assertTrue(ui.target.valid)
        self.assertLess(ui.target.candidates["R"][0], 370)
        self.assertEqual(ui.target.mask[240, 395], 0)

    def test_forced_ambiguous_body_never_reuses_valid_full_object_candidates(self):
        detection = object_detection((270, 120, 370, 360), "toilet", 61)
        detection.mask[160:280, 190:450] = 255
        detection.bbox_xyxy = (190, 120, 450, 360)
        ui, _ = self.make_ui([[detection]])
        ui.analyze(frame())
        self.assertTrue(ui.target.valid)
        selected_id = ui.selected_id
        ui.handle_key(ord("t"))
        self.assertEqual(ui.selected_id, selected_id)
        self.assertFalse(ui.body_regions[selected_id].valid)
        self.assertFalse(ui.target.valid)
        self.assertEqual(ui.target.candidates, {})
        self.assertEqual(np.count_nonzero(ui.aim_masks[selected_id]), 0)

    def test_scaled_click_selects_an_automatically_found_object_and_freezes(self):
        detections = [object_detection((100, 120, 220, 360)),
                      object_detection((420, 120, 540, 360), "book", 73, 0.8)]
        ui, _ = self.make_ui([detections])
        ui.analyze(frame())
        ui.render()
        right_id = next(item.track_id for item in ui.objects if item.detection.class_name == "book")
        # Display is half size, so (240,120) corresponds to RGB pixel (480,240).
        ui.mouse(cv2.EVENT_LBUTTONDOWN, 240, 120, 0, None)
        self.assertEqual(ui.selected_id, right_id)
        self.assertTrue(ui.frozen)
        self.assertTrue(ui.target.valid)

    def test_selected_object_with_invalid_candidates_does_not_jump_to_other_object(self):
        selected = object_detection((270, 120, 370, 360))
        other = object_detection((100, 120, 220, 360), "book", 73, 0.8)
        ambiguous = object_detection((270, 120, 370, 360))
        # A ring has equally wide left/right runs at the comparison height.
        # Keep the class and bbox stable so this remains the selected object.
        ambiguous.mask[130:350, 280:360] = 0
        ui, _ = self.make_ui([[selected, other], [ambiguous, other]])
        ui.analyze(frame(index=1))
        selected_id = ui.selected_id
        self.assertTrue(ui.target.valid)
        self.assertEqual(ui.target.mask[240, 320], 255)
        ui.analyze(frame(index=2))
        self.assertEqual(ui.selected_id, selected_id)
        self.assertFalse(ui.target.valid)
        self.assertFalse(ui.body_regions[selected_id].valid)
        self.assertEqual(ui.target.candidates, {})
        self.assertEqual(len(ui.objects), 2)
        self.assertTrue(any(target.valid for target_id, target in ui.targets.items()
                            if target_id != selected_id))

    def test_border_clipped_object_retains_outline_but_has_no_aiming_candidates(self):
        ui, _ = self.make_ui([[object_detection((270, 0, 370, 360))]])
        ui.analyze(frame())
        self.assertEqual(len(ui.objects), 1)
        target = ui.targets[ui.objects[0].track_id]
        self.assertFalse(target.valid)
        self.assertEqual(target.status, "clipped_object")
        self.assertEqual(target.candidates, {})
        # An invalid body mask must not become a fallback aiming region. The
        # full detection remains available to render the object's outline.
        self.assertGreater(np.count_nonzero(ui.objects[0].detection.mask), 0)

    def test_candidate_selection_freezes_and_ignores_new_frame(self):
        ui, detector = self.make_ui([[object_detection((270, 120, 370, 360))]])
        original = frame(value=70, index=1)
        ui.analyze(original)
        ui.handle_key(ord("1"))
        self.assertEqual(ui.selected, "L")
        self.assertTrue(ui.frozen)
        ui.analyze(frame(value=140, index=2))
        self.assertEqual(detector.calls, 1)
        np.testing.assert_array_equal(ui.frame.color_bgr, original.color_bgr)
        self.assertEqual(ui.frame.metadata["color_frame_index"], 1)
        ui.handle_key(ord("3"))
        self.assertEqual(ui.selected, "R")

    def test_resume_clears_frozen_image_and_masks_before_next_detection(self):
        ui, _ = self.make_ui([[object_detection((270, 120, 370, 360))]])
        ui.analyze(frame())
        ui.handle_key(ord("2"))
        self.assertTrue(ui.frozen)
        ui.handle_key(32)
        self.assertFalse(ui.frozen)
        self.assertIsNone(ui.frame)
        self.assertEqual(ui.objects, [])
        self.assertEqual(ui.targets, {})
        self.assertIsNone(ui.selected_id)

    def test_wrong_resolution_model_mask_is_rejected(self):
        malformed = object_detection((270, 120, 370, 360))
        malformed.mask = np.ones((240, 320), np.uint8) * 255
        ui, _ = self.make_ui([[malformed]])
        with self.assertRaises((ValueError, RuntimeError)):
            ui.analyze(frame())

    def test_saved_rgb_trial_matches_selected_mask_and_model(self):
        with tempfile.TemporaryDirectory() as directory:
            detection = handled_cup("right")
            ui, detector = self.make_ui([[detection]],
                                        Path(directory) / "자동 인식 결과")
            original = frame(value=80, index=23)
            ui.analyze(original)
            ui.handle_key(ord("3"))
            target = ui.save()
            self.assertIsNotNone(target)
            record = json.loads((target / "candidates.json").read_text(encoding="utf-8"))
            self.assertFalse(record["depth_used"])
            self.assertEqual(record["model"], detector.model_info)
            self.assertEqual(record["camera"]["color_frame_index"], 23)
            self.assertEqual(record["selected_candidate"], "R")
            self.assertEqual(record["selected_pixel_uv"], list(ui.target.candidates["R"]))
            self.assertEqual(record["schema_version"], 5)
            saved_object = next(obj for obj in record["objects"] if obj["id"] == ui.selected_id)
            self.assertTrue(saved_object["body"]["valid"])
            self.assertEqual(saved_object["body"], ui.body_regions[ui.selected_id].to_dict())
            body_mask = cv2.imdecode(np.fromfile(target / saved_object["body_mask_file"], np.uint8), cv2.IMREAD_GRAYSCALE)
            raw_mask = cv2.imdecode(np.fromfile(target / saved_object["model_mask_file"], np.uint8), cv2.IMREAD_GRAYSCALE)
            object_mask = cv2.imdecode(np.fromfile(target / saved_object["object_mask_file"], np.uint8), cv2.IMREAD_GRAYSCALE)
            self.assertEqual(body_mask[240, 395], 0)
            self.assertEqual(object_mask[240, 395], 255)
            np.testing.assert_array_equal(raw_mask, detection.mask)
            restored = cv2.imdecode(np.fromfile(target / "color.png", np.uint8), cv2.IMREAD_COLOR)
            np.testing.assert_array_equal(restored, original.color_bgr)
            restored_mask = cv2.imdecode(np.fromfile(target / "mask.png", np.uint8), cv2.IMREAD_GRAYSCALE)
            np.testing.assert_array_equal(restored_mask, ui.target.mask)
            self.assertFalse((target / "frame.npz").exists())

    def test_empty_detection_cannot_be_saved_as_a_valid_aiming_trial(self):
        with tempfile.TemporaryDirectory() as directory:
            ui, _ = self.make_ui([[]], directory)
            ui.analyze(frame())
            self.assertIsNone(ui.save())
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()

"""Contract checks for automatic RGB instance parsing without a neural runtime."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest

import numpy as np

from gemini_surface_probe.auto_segment import Segmenter, SegmentationError


class Tensor:
    def __init__(self, value): self.value = np.asarray(value)
    def detach(self): return self
    def cpu(self): return self
    def numpy(self): return self.value


class Model:
    names = {0: "person", 1: "cup", 2: "book", 3: "bottle"}
    task = "segment"

    def __init__(self, masks=None, boxes=None, classes=None, scores=None, shape=(48, 64)):
        masks = np.ones((1, *shape), np.float32) if masks is None else masks
        count = len(masks)
        boxes = np.tile([4, 5, shape[1] - 3, shape[0] - 4], (count, 1)) if boxes is None else boxes
        classes = np.ones(count) if classes is None else classes
        scores = np.full(count, .9) if scores is None else scores
        self.result = SimpleNamespace(
            orig_shape=shape, speed={"inference": 3.2},
            boxes=SimpleNamespace(xyxy=Tensor(boxes), conf=Tensor(scores), cls=Tensor(classes)),
            masks=SimpleNamespace(data=Tensor(masks)))
        self.call = None

    def predict(self, **kwargs):
        self.call = kwargs
        return [self.result]


class AutoSegmentationTests(unittest.TestCase):
    image = np.full((48, 64, 3), [10, 20, 30], np.uint8)

    def backend(self, model, **kwargs):
        return Segmenter("missing-test-model.pt", model=model, **kwargs)

    def test_automatic_full_rgb_input_preserves_holes_and_bgr_values(self):
        masks = np.zeros((1, 48, 64), np.float32)
        masks[0, 5:40, 4:60] = 1
        masks[0, 15:25, 10:20] = 0
        model = Model(masks=masks)
        backend = self.backend(model)
        found = backend.predict(self.image)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].class_name, "cup")
        self.assertEqual(found[0].mask[18, 15], 0)
        self.assertEqual(found[0].mask[30, 30], 255)
        np.testing.assert_array_equal(model.call["source"], self.image)
        self.assertTrue(model.call["retina_masks"])
        self.assertFalse(model.call["save"])
        self.assertFalse(model.call["stream"])
        self.assertEqual(model.call["classes"], [1, 2, 3])
        self.assertNotIn("roi", model.call)
        self.assertNotIn("depth", model.call)
        self.assertFalse(found[0].to_dict()["depth_used"])
        self.assertGreaterEqual(backend.last_inference_ms, 0)

    def test_requested_names_are_resolved_from_actual_model_table(self):
        model = Model(masks=np.ones((2, 48, 64)), classes=[1, 2])
        backend = self.backend(model, class_names=["BOOK"])
        found = backend.predict(self.image)
        self.assertEqual(model.call["classes"], [2])
        self.assertEqual([item.class_name for item in found], ["book"])
        with self.assertRaisesRegex(ValueError, "not supported"):
            self.backend(model, class_names=["cardboard box"])

    def test_person_low_confidence_and_empty_mask_are_not_returned(self):
        masks = np.ones((4, 48, 64))
        masks[2] = 0
        model = Model(masks=masks, classes=[0, 1, 2, 3], scores=[.9, .2, .9, .8])
        objects = self.backend(model).predict(self.image)
        self.assertEqual([item.class_name for item in objects], ["bottle"])

    def test_empty_detection_does_not_create_rectangle_fallback(self):
        model = Model(masks=np.empty((0, 48, 64)))
        model.result.masks = None
        self.assertEqual(self.backend(model).predict(self.image), [])

    def test_mismatched_or_letterboxed_mask_is_rejected_not_stretched(self):
        model = Model(masks=np.ones((1, 32, 32)), shape=(48, 64))
        with self.assertRaisesRegex(SegmentationError, "RGB resolution"):
            self.backend(model).predict(self.image)

    def test_boxes_without_segmentation_mask_are_rejected(self):
        model = Model()
        model.result.masks = None
        with self.assertRaisesRegex(SegmentationError, "without instance masks"):
            self.backend(model).predict(self.image)

    def test_frame_dimensions_must_match_result_dimensions(self):
        model = Model()
        model.result.orig_shape = (100, 100)
        with self.assertRaisesRegex(SegmentationError, "submitted RGB"):
            self.backend(model).predict(self.image)

    def test_invalid_input_and_parameters_fail_before_inference(self):
        model = Model()
        backend = self.backend(model)
        with self.assertRaises(ValueError): backend.predict(self.image.astype(float))
        with self.assertRaises(ValueError): backend.predict(self.image[:, :, 0])
        with self.assertRaises(ValueError): self.backend(model, confidence=float("nan"))
        with self.assertRaises(ValueError): self.backend(model, image_size=641)
        with self.assertRaises(ValueError): self.backend(model, class_names=[])
        self.assertIsNone(model.call)

    def test_mask_buffer_owned_and_export_has_no_raw_tensor(self):
        model = Model()
        found = self.backend(model).predict(self.image)
        model.result.masks.data.value.fill(0)
        self.assertGreater(np.count_nonzero(found[0].mask), 0)
        import json
        dumped = json.dumps(found[0].to_dict(), allow_nan=False)
        self.assertIn('"mask_area_px"', dumped)
        self.assertNotIn('"mask":', dumped)

    def test_missing_model_fails_without_import_or_download(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "not-there.pt"
            with self.assertRaisesRegex(SegmentationError, "No model is downloaded"):
                Segmenter(missing)
            self.assertFalse(missing.exists())

    def test_prompt_free_yoloe_loader_keeps_model_vocabulary(self):
        factories = []
        settings_updates = []
        def build(kind):
            def factory(path, **kwargs):
                factories.append((kind, path, kwargs))
                return Model()
            return factory
        fake_package = SimpleNamespace(YOLO=build("YOLO"), YOLOE=build("YOLOE"),
                                       settings=SimpleNamespace(update=lambda value: settings_updates.append(value)))
        with tempfile.TemporaryDirectory() as directory:
            model_path = Path(directory) / "yoloe-26n-seg-pf.pt"
            model_path.write_bytes(b"unit-test-model")
            with patch.dict("sys.modules", {"ultralytics": fake_package}):
                backend = Segmenter(model_path)
        self.assertEqual(factories[0][0], "YOLOE")
        self.assertEqual(backend.names, Model.names)
        self.assertEqual(settings_updates, [{"sync": False}])
        self.assertEqual(len(backend.model_info["model_sha256"]), 64)

    def test_human_parts_are_excluded_by_exact_name_not_substring(self):
        model = Model(masks=np.ones((3, 48, 64)), classes=[0, 1, 2])
        model.names = {0: "hand", 1: "armchair", 2: "woman"}
        backend = self.backend(model)
        objects = backend.predict(self.image)
        self.assertEqual([obj.class_name for obj in objects], ["armchair"])


if __name__ == "__main__":
    unittest.main()

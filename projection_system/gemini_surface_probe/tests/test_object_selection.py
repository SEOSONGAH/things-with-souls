from types import SimpleNamespace
import unittest

import numpy as np

from gemini_surface_probe.object_selection import ObjectTracker, bbox_iou, choose_default


def detection(box, name="cup", confidence=0.8):
    return SimpleNamespace(bbox_xyxy=box, class_name=name, confidence=confidence,
                           mask=np.ones((10, 10), np.uint8))


class ObjectTrackerTests(unittest.TestCase):
    def test_ids_follow_moving_objects_when_detection_order_changes(self):
        tracker = ObjectTracker()
        first = tracker.update([detection((10, 10, 50, 60)),
                                detection((100, 20, 140, 70), "book")])
        second = tracker.update([detection((103, 20, 143, 70), "book"),
                                 detection((12, 12, 52, 62))])
        self.assertEqual([item.track_id for item in second],
                         [first[1].track_id, first[0].track_id])

    def test_changed_class_does_not_inherit_previous_id(self):
        tracker = ObjectTracker()
        first = tracker.update([detection((10, 10, 50, 60))])[0]
        second = tracker.update([detection((10, 10, 50, 60), "bottle")])[0]
        self.assertNotEqual(first.track_id, second.track_id)

    def test_disappearance_removes_target_and_reappearance_gets_new_id(self):
        tracker = ObjectTracker()
        first = tracker.update([detection((10, 10, 50, 60))])[0]
        self.assertEqual(tracker.update([]), [])
        second = tracker.update([detection((10, 10, 50, 60))])[0]
        self.assertNotEqual(first.track_id, second.track_id)

    def test_one_to_one_matching_does_not_duplicate_an_id(self):
        tracker = ObjectTracker()
        old = tracker.update([detection((10, 10, 50, 60))])[0]
        found = tracker.update([detection((10, 10, 50, 60)), detection((11, 10, 51, 60))])
        self.assertEqual(len({item.track_id for item in found}), 2)
        self.assertEqual(found[0].track_id, old.track_id)

    def test_returned_detection_and_mask_are_from_current_frame(self):
        tracker = ObjectTracker()
        tracker.update([detection((10, 10, 50, 60))])
        current = detection((11, 10, 51, 60))
        current.mask.fill(0)
        found = tracker.update([current])[0]
        self.assertIs(found.detection, current)
        self.assertEqual(np.count_nonzero(found.detection.mask), 0)

    def test_low_overlap_and_invalid_boxes_are_not_reused(self):
        tracker = ObjectTracker(iou_threshold=0.3)
        old = tracker.update([detection((0, 0, 10, 10))])[0]
        # Horizontal shift of six gives IoU 0.25, below the association cutoff.
        moved = tracker.update([detection((6, 0, 16, 10))])[0]
        self.assertNotEqual(old.track_id, moved.track_id)
        self.assertEqual(tracker.update([detection((0, 0, 0, 10)),
                                         detection((0, 0, np.nan, 10))]), [])
        self.assertEqual(bbox_iou((0, 0, 10, 10), (5, 0, 15, 10)), 1 / 3)


class DefaultSelectionTests(unittest.TestCase):
    def test_nearest_center_is_selected_without_class_priority(self):
        found = ObjectTracker().update([detection((10, 10, 30, 30), "cup", 0.99),
                                        detection((80, 80, 120, 120), "book", 0.6)])
        self.assertEqual(choose_default(found, (200, 200, 3)).track_id, found[1].track_id)

    def test_only_candidate_eligible_ids_can_be_selected(self):
        found = ObjectTracker().update([detection((80, 80, 120, 120)),
                                        detection((20, 20, 60, 60), "book")])
        self.assertEqual(choose_default(found, (200, 200), {found[1].track_id}).track_id,
                         found[1].track_id)
        self.assertIsNone(choose_default(found, (200, 200), set()))
        self.assertIsNone(choose_default([], (200, 200)))

    def test_tiny_or_offscreen_regions_are_not_default_targets(self):
        found = ObjectTracker().update([detection((99, 99, 101, 101)),
                                        detection((210, 80, 240, 120)),
                                        detection((20, 20, 60, 60), "book")])
        self.assertEqual(choose_default(found, (200, 200)).track_id, found[2].track_id)

    def test_equal_distance_tie_prefers_confidence(self):
        found = ObjectTracker().update([detection((30, 80, 70, 120), confidence=0.6),
                                        detection((130, 80, 170, 120), confidence=0.9)])
        self.assertEqual(choose_default(found, (200, 200)).track_id, found[1].track_id)

    def test_invalid_selection_parameters_fail_explicitly(self):
        with self.assertRaises(ValueError):
            ObjectTracker(0)
        with self.assertRaises(ValueError):
            choose_default([], (0, 200))
        with self.assertRaises(ValueError):
            choose_default([], (200, 200), min_area_fraction=-0.1)


if __name__ == "__main__":
    unittest.main()

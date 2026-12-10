"""Reject unusable raw projection outlines before refinement; no hardware."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from auto_segment import DetectedObject
from projection_bridge import validate_object_outline, projection_region, build_multi_packet
from rgb_camera import RGBFrame


SHAPE = (120, 160)


def detection(box=(30, 20, 70, 100), label='candidate', confidence=.8):
    x0, y0, x1, y1 = box
    mask = np.zeros(SHAPE, np.uint8)
    mask[y0:y1, x0:x1] = 255
    return DetectedObject(mask, tuple(box), 4422, label, confidence)


def frame(index=1):
    return RGBFrame(np.full((*SHAPE, 3), 75, np.uint8),
                    {'source': 'unit-test', 'color_frame_index': index, 'depth_used': False})


class ProjectionCandidateFilterTests(unittest.TestCase):
    def make_ui(self, batches, projection=True):
        model = Mock()
        model.predict.side_effect = batches
        args = ['--headless', '--rgb-only']
        if projection:
            args += ['--projection-mode', '--multi-object']
        return AutoAimUI(parse_args(args), model)

    def test_every_clipped_edge_is_removed_before_refinement_or_tracking(self):
        clipped = [detection(box) for box in ((0,20,30,60), (120,20,160,60),
                                             (30,0,70,40), (30,90,70,120))]
        kept = detection(label='water purifier', confidence=.798)
        ui = self.make_ui([clipped + [kept]])
        with patch('app.refine_mask', side_effect=lambda image, mask: (mask.copy(), {'status':'test'})) as refine:
            ui.analyze(frame())
        self.assertEqual(refine.call_count, 1)
        self.assertIs(refine.call_args.args[1], kept.mask)
        self.assertEqual(len(ui.objects), 1)
        self.assertIs(ui.objects[0].detection, kept)
        self.assertEqual(ui.objects[0].track_id, 1)
        self.assertEqual(kept.class_name, 'water purifier')
        self.assertEqual(kept.confidence, .798)
        self.assertTrue(ui.outline_ready(1))

    def test_large_complete_outline_and_holes_are_retained_without_area_cap(self):
        large = detection((1,1,159,119))
        large.mask[45:65,65:85] = 0
        ui = self.make_ui([[large]])
        with patch('app.refine_mask', side_effect=lambda image, mask: (mask.copy(), {})):
            ui.analyze(frame())
        self.assertEqual(len(ui.objects), 1)
        mask, region = projection_region(ui, 1, validate_outline=True)
        self.assertEqual(region, 'object')
        np.testing.assert_array_equal(mask, large.mask)
        self.assertFalse(mask[45:65,65:85].any())

    def test_malformed_tiny_and_degenerate_masks_do_not_reach_refinement(self):
        malformed = []
        for mask in (np.zeros((119,160),np.uint8), np.ones(SHAPE,bool), None,
                     np.zeros(SHAPE,np.uint8), np.ones((*SHAPE,3),np.uint8)):
            item = detection(); item.mask = mask; malformed.append(item)
        tiny = detection(); tiny.mask[:] = 0; tiny.mask[10:12,10:12] = 255
        line = detection(); line.mask[:] = 0; line.mask[50,40:65] = 255
        malformed += [tiny, line]
        ui = self.make_ui([malformed])
        with patch('app.refine_mask') as refine:
            ui.analyze(frame())
        refine.assert_not_called()
        self.assertEqual(ui.objects, [])
        self.assertEqual(ui.targets, {})
        self.assertFalse(ui.selection_ready)

    def test_ring_limit_matches_transmitted_outline_contract(self):
        item = detection((10,10,150,110))
        for row in range(6):
            for col in range(6):
                item.mask[15+row*14:18+row*14,15+col*20:18+col*20] = 0
        with self.assertRaisesRegex(ValueError, 'too_many_outline_rings'):
            validate_object_outline(item.mask, SHAPE, validate_contours=True)
        ui = self.make_ui([[item]])
        with patch('app.refine_mask') as refine:
            ui.analyze(frame())
        refine.assert_not_called()
        self.assertEqual(ui.objects, [])

    def test_legacy_analysis_keeps_clipped_detection_and_existing_shape_error(self):
        clipped = detection((0,20,40,80))
        ui = self.make_ui([[clipped]], projection=False)
        with patch('app.refine_mask', side_effect=lambda image, mask: (mask.copy(), {})) as refine:
            ui.analyze(frame())
        refine.assert_called_once()
        self.assertEqual(len(ui.objects), 1)
        malformed = detection(); malformed.mask = np.zeros((119,160),np.uint8)
        ui = self.make_ui([[malformed]], projection=False)
        with self.assertRaisesRegex(ValueError, 'sizes must match'):
            ui.analyze(frame())

    def test_next_analysis_keeps_identity_but_lost_selection_is_never_substituted(self):
        a, b = detection(), detection((90,20,130,100), 'second')
        clipped = detection((0,0,160,120), 'background')
        moved_a = detection((31,20,71,100))
        ui = self.make_ui([[clipped,a,b], [b,moved_a,clipped], [b,clipped], [clipped], [a]])
        with patch('app.refine_mask', side_effect=lambda image, mask: (mask.copy(), {})):
            ui.analyze(frame(1))
            original_ids = {obj.detection.class_name:obj.track_id for obj in ui.objects}
            selected = original_ids['candidate']
            ui.selected_ids = {selected}
            ui.media_assignments = {selected:'B'}
            ui.analyze(frame(2))
            self.assertEqual({obj.detection.class_name:obj.track_id for obj in ui.objects}, original_ids)
            self.assertEqual(ui.selected_ids, {selected})
            self.assertEqual(ui.media_assignments, {selected:'B'})
            ui.analyze(frame(3))
            self.assertEqual(ui.selected_ids, set())
            self.assertEqual(ui.media_assignments, {})
            self.assertFalse(ui.selection_ready)
            packet = build_multi_packet(ui, session_id='test', sequence=0, object_ids=ui.selected_ids)
            self.assertEqual(packet['targets'], [])
            ui.analyze(frame(4))
            self.assertEqual(ui.objects, [])
            self.assertEqual(ui.refined_masks, {})
            self.assertEqual(ui.targets, {})
            self.assertIsNone(ui.selected_id)
            ui.analyze(frame(5))
            self.assertNotEqual(ui.objects[0].track_id, selected)
            self.assertEqual(ui.selected_ids, set())


if __name__ == '__main__':
    unittest.main()

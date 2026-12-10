"""Host-independent adapter checks; not a native TouchDesigner execution test."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np


SOURCE = Path(__file__).resolve().parents[1]


class Parameter:
    def __init__(self, value):
        self.val = value

    def eval(self):
        return self.val


class Owner:
    def __init__(self):
        self.par = SimpleNamespace(**{key: Parameter(value) for key, value in {
            'Sourcefolder': str(SOURCE), 'Width': 100, 'Height': 80,
            'Timeout': 2., 'Outputenabled': True, 'Preview': True,
            'Calibration': False, 'Calibrationfile': str(SOURCE / 'nonexistent_calibration.json'),
        }.items()})
        self.status = SimpleNamespace(text='')

    def op(self, name):
        return self.status if name == 'status' else None


class ScriptOutput:
    def copyNumpyArray(self, array):
        self.array = array.copy()


def encoded_packet():
    return json.dumps({
        'schema': 'gemini_td_projection', 'version': 1, 'session_id': 'adapter-test',
        'sequence': 0, 'sent_at_unix': 1., 'reason': 'test',
        'source': {'width': 100, 'height': 80, 'held': True, 'static': True, 'depth_used': False},
        'target': {'id': 1, 'label': 'test object', 'confidence': .9, 'region': 'object',
                   'contours': [{'points': [[.1, .1], [.4, .1], [.4, .4], [.1, .4]], 'hole': False}],
                   'bbox_uv': [.1, .1, .4, .4], 'center_uv': [.25, .25], 'candidates': {}},
    }).encode('utf-8')


class TouchDesignerAdapterTests(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location('adapter_under_test', Path(__file__).with_name('runtime.py'))
        self.runtime = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runtime)
        self.owner = Owner()
        self.runtime.me = SimpleNamespace(parent=lambda: self.owner)
        self.output = ScriptOutput()

    def test_marker_pattern_is_flipped_once_for_top_array_orientation(self):
        self.owner.par.Calibration.val = True
        self.runtime.render(self.output)
        renderer, _ = self.runtime._runtime()
        expected = renderer.calibration_pattern(100, 80)
        np.testing.assert_array_equal(self.output.array, expected[::-1])
        self.assertTrue(self.output.array.flags.c_contiguous)

    def test_custom_marker_parameters_reach_the_renderer_without_extra_flip(self):
        box = (.35, .65, .65, .85)
        for name, value in zip(('Markerleft', 'Markertop', 'Markerright', 'Markerbottom'), box):
            setattr(self.owner.par, name, Parameter(value))
        self.owner.par.Calibration.val = True
        self.runtime.render(self.output)
        renderer, _ = self.runtime._runtime()
        expected = renderer.calibration_pattern(100, 80, marker_box=box)
        np.testing.assert_array_equal(self.output.array, expected[::-1])

    def test_invalid_marker_box_blacks_out_instead_of_using_old_positions(self):
        for name, value in zip(('Markerleft', 'Markertop', 'Markerright', 'Markerbottom'), (.8, .2, .1, .9)):
            setattr(self.owner.par, name, Parameter(value))
        self.owner.par.Calibration.val = True
        self.runtime.render(self.output)
        self.assertFalse(self.output.array[..., :3].any())
        self.assertIn('OUTPUT BLACK', self.owner.status.text)

    def test_missing_calibration_blacks_out_previous_preview(self):
        with patch.object(self.runtime.time, 'monotonic', return_value=10.):
            self.assertTrue(self.runtime.receive(encoded_packet()))
            self.runtime.render(self.output)
            self.assertTrue(self.output.array[..., :3].any())
            self.owner.par.Preview.val = False
            self.runtime.render(self.output)
            self.assertFalse(self.output.array[..., :3].any())
            self.assertIn('OUTPUT BLACK', self.owner.status.text)

    def test_timeout_is_checked_during_render_without_another_packet(self):
        with patch.object(self.runtime.time, 'monotonic', return_value=10.):
            self.runtime.receive(encoded_packet())
        with patch.object(self.runtime.time, 'monotonic', return_value=12.1):
            self.runtime.render(self.output)
        self.assertFalse(self.output.array[..., :3].any())
        self.assertIn('stale', self.owner.status.text)

    def test_reset_for_new_project_discards_old_target(self):
        self.assertTrue(self.runtime.receive(encoded_packet()))
        self.runtime.reset()
        self.runtime.render(self.output)
        self.assertFalse(self.output.array[..., :3].any())
        self.assertIn('waiting_packet', self.owner.status.text)

    def test_disabled_output_and_missing_renderer_fail_to_black(self):
        self.owner.par.Outputenabled.val = False
        self.runtime.render(self.output)
        self.assertFalse(self.output.array[..., :3].any())
        self.assertTrue(np.all(self.output.array[..., 3] == 255))
        self.owner.par.Outputenabled.val = True
        self.owner.par.Sourcefolder.val = str(SOURCE / 'missing_source')
        self.assertFalse(self.runtime.receive(encoded_packet()))
        self.runtime.render(self.output)
        self.assertFalse(self.output.array[..., :3].any())
        self.assertIn('OUTPUT BLACK', self.owner.status.text)


if __name__ == '__main__':
    unittest.main()

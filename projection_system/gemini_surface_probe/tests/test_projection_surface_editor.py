"""Editor lifecycle/identity/profile checks without Tk windows or hardware."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_surface_editor import (SurfaceSession, SurfaceEditor, make_profile, read_profile,
    calibration_fingerprint, surface_to_projector, projector_to_surface, center_is_on_mask)
from projection_surface import default_surface_settings
from test_projection_render import packet, calibration


class SurfaceEditorModelTests(unittest.TestCase):
    def test_unchanged_geometry_keeps_edits_but_changed_outline_drops_them(self):
        model = SurfaceSession(100, 80, calibration())
        data = packet()
        model.sync(data, 10.)
        model.change(3, brightness=.25, mode='ripple')
        model.sync(packet(sequence=1), 11.)
        self.assertEqual(model.settings[3]['brightness'], .25)
        self.assertEqual(model.settings[3]['mode'], 'ripple')
        changed = packet(sequence=2)
        changed['target']['contours'][0]['points'][0] = [.15, .1]
        model.sync(changed, 12.)
        self.assertEqual(model.settings[3]['mode'], 'grid')
        self.assertNotEqual(model.settings[3]['brightness'], .25)

    def test_removed_target_or_new_session_never_reuses_track_id_settings(self):
        model = SurfaceSession(100, 80, calibration())
        model.sync(packet(), 10.)
        settings_reference = model.settings
        model.change(3, mode='ripple')
        model.sync(None, 11.)
        self.assertEqual(settings_reference, {})
        self.assertIsNone(model.selected_id)
        model.sync(packet(session='new'), 12.)
        self.assertIs(model.settings, settings_reference)
        self.assertEqual(model.settings[3]['mode'], 'grid')

    def test_bad_mapping_removes_editable_surface(self):
        model = SurfaceSession(100, 80, None)
        model.sync(packet(), 10.)
        self.assertEqual(model.settings, {})
        self.assertIsNone(model.selected_id)
        self.assertTrue(model.error)

    def test_initial_ripple_mode_and_reset_to_grid(self):
        model = SurfaceSession(100, 80, calibration(), initial_effect='ripple')
        model.sync(packet(), 10.)
        self.assertEqual(model.settings[3]['mode'], 'ripple')
        model.reset(3, 11.)
        self.assertEqual(model.settings[3]['mode'], 'grid')

    def test_changing_one_target_does_not_mutate_another(self):
        data = packet()
        other = deepcopy(data['target'])
        other['id'] = 8
        data.update(version=2, targets=[data.pop('target'), other])
        model = SurfaceSession(100, 80, calibration())
        model.sync(data, 10.)
        untouched = deepcopy(model.settings[8])
        model.change(3, mode='ripple', center_uv=[.2, .3])
        self.assertEqual(model.settings[8], untouched)
        data['targets'] = [other]
        model.sync(data, 11.)
        self.assertEqual(list(model.settings), [8])

    def test_center_roundtrip_uses_perspective_not_bbox_coordinates(self):
        mask = np.zeros((80, 100), bool)
        mask[10:70, 10:90] = True
        spec = default_surface_settings(mask)
        spec['quad_uv'] = [[.2, .1], [.7, .2], [.9, .8], [.1, .9]]
        center = [.3, .6]
        projected = surface_to_projector(spec, center)
        np.testing.assert_allclose(projector_to_surface(spec, projected), center, atol=1e-6)
        self.assertGreater(np.linalg.norm(projected - center), .03)

    def test_profiles_require_matching_display_and_calibration_and_reset_time(self):
        mask = np.zeros((80, 100), bool)
        mask[10:70, 10:90] = True
        spec = default_surface_settings(mask, now=100.)
        spec.update(mode='ripple', brightness=.3)
        data = make_profile(spec, 100, 80, calibration())
        self.assertEqual(spec['started_at'], 100.)
        self.assertFalse(data['physical_alignment_verified'])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'profile.json'
            path.write_text(json.dumps(data), encoding='utf-8')
            loaded = read_profile(path, 100, 80, calibration(), now=20.)
            self.assertEqual(loaded['started_at'], 20.)
            self.assertEqual(loaded['brightness'], .3)
            with self.assertRaises(ValueError):
                read_profile(path, 101, 80, calibration(), now=20.)
            changed = calibration([[.8, 0., 0.], [0., .8, 0.], [0., 0., 1.]])
            with self.assertRaises(ValueError):
                read_profile(path, 100, 80, changed, now=20.)
            data['surface']['quad_uv'] = [[0., 0.], [1., 1.], [1., 0.], [0., 1.]]
            path.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaises(ValueError):
                read_profile(path, 100, 80, calibration(), now=20.)

    def test_valid_corner_move_can_put_center_outside_mask_or_in_hole(self):
        mask = np.zeros((80, 100), bool)
        mask[10:60, 10:50] = True
        spec = default_surface_settings(mask)
        self.assertTrue(center_is_on_mask(spec, mask))
        spec['quad_uv'] = [[.55, .1], [.95, .1], [.95, .8], [.55, .8]]
        self.assertFalse(center_is_on_mask(spec, mask))
        spec['quad_uv'] = [[.1, .1], [.5, .1], [.5, .8], [.1, .8]]
        spec['center_uv'] = [.5, .5]
        center = surface_to_projector(spec, spec['center_uv'])
        x, y = np.rint(center * [99, 79]).astype(int)
        mask[y, x] = False
        self.assertFalse(center_is_on_mask(spec, mask))

    def test_preview_profiles_cannot_be_reused_as_physical_calibration(self):
        self.assertNotEqual(calibration_fingerprint(None, True), calibration_fingerprint(None, False))

    def test_modal_file_dialog_waits_until_next_update_after_black_request(self):
        editor = SurfaceEditor.__new__(SurfaceEditor)
        editor.closed = editor.paused = False
        editor._pending_dialog = None
        editor.settings = {3: {'mode': 'grid'}}
        editor.model = SimpleNamespace(selected_id=3, fingerprints={3: 'same'}, error='', sync=Mock())
        editor._last_selection, editor._last_geometry = 3, 'same'
        editor._last_draw = 100.
        editor._invalidate = Mock()
        editor.status_var = Mock()
        editor.pause_button = Mock()
        editor.tk = SimpleNamespace(TclError=RuntimeError)
        events = []
        dialog = lambda: events.append('dialog')
        first = [True]

        def update_ui():
            events.append('ui')
            if first[0]:
                first[0] = False
                editor._queue_dialog(dialog)

        editor.root = SimpleNamespace(update=update_ui, update_idletasks=Mock())
        editor.update(packet(), np.zeros((80, 100, 4), np.uint8), 10.)
        self.assertTrue(editor.paused)
        self.assertEqual(events, ['ui'])
        # Receiver renders paused black after update() returns, then calls again.
        events.append('projector_black')
        editor.update(packet(), np.zeros((80, 100, 4), np.uint8), 10.1)
        self.assertEqual(events, ['ui', 'projector_black', 'dialog', 'ui'])
        self.assertTrue(editor.paused)


if __name__ == '__main__':
    unittest.main()

"""Planar correspondence, reversible drafts and fresh-camera gates without Tk."""
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from planar_surface_editor import (PlanarSurfaceEditor, PlanarSurfaceModel, Viewport,
    checked_quad, camera_target_mask, fixed_crop, initial_projector_quad, map_points,
    moved_quad, point_inside, projector_crop, editor_geometry, MARKER_UV, UNIT_QUAD)
from test_projection_render import calibration
from test_scenario_runtime import scene_packet


FACE = [[.2, .2], [.8, .2], [.8, .8], [.2, .8]]


class PlanarGeometryTests(unittest.TestCase):
    def test_initial_window_and_minimum_size_fit_small_monitor_work_area(self):
        for work_area in ((0, 0, 1024, 728), (0, 0, 930, 718), (0, 0, 800, 560)):
            with self.subTest(work_area=work_area):
                width, height, x, y, min_width, min_height = editor_geometry(work_area)
                self.assertLessEqual(x + width, work_area[2] - 16)
                self.assertLessEqual(y + height + 32, work_area[3])
                self.assertLessEqual(min_width, width)
                self.assertLessEqual(min_height, height)
                self.assertLess(height, 730)

    def test_work_area_geometry_supports_other_monitor_origins(self):
        area = (-1920, 0, 0, 1040)
        width, height, x, y, _, _ = editor_geometry(area)
        self.assertEqual((width, height), (1240, 840))
        self.assertGreaterEqual(x, area[0])
        self.assertLessEqual(x + width, area[2])
        self.assertGreaterEqual(y, area[1])
        self.assertLessEqual(y + height + 32, area[3])

    def test_quads_reject_crossing_reversal_nan_and_outside_screen(self):
        self.assertEqual(checked_quad(FACE), FACE)
        bad = [FACE[:3], [FACE[0], FACE[2], FACE[1], FACE[3]], list(reversed(FACE)),
               [[float('nan'), .2], *FACE[1:]], [[-.01, .2], *FACE[1:]]]
        for points in bad:
            with self.subTest(points=points), self.assertRaises(ValueError):
                checked_quad(points)

    def test_camera_mask_excludes_holes_and_background(self):
        packet = scene_packet()
        mask = camera_target_mask(packet, packet['target'])
        self.assertEqual(mask.shape, (80, 100))
        self.assertTrue(point_inside(mask, [.2, .2]))
        self.assertFalse(point_inside(mask, [.5, .5]))
        self.assertFalse(point_inside(mask, [.05, .05]))
        self.assertFalse(point_inside(mask, [-.1, .5]))

    def test_global_estimate_uses_homography_and_does_not_change_input(self):
        matrix = [[.8, .03, .04], [.02, .7, .08], [.1, .05, 1.]]
        source = deepcopy(FACE)
        estimated = initial_projector_quad(source, calibration(matrix))
        homogeneous = np.column_stack((source, np.ones(4))) @ np.asarray(matrix).T
        np.testing.assert_allclose(estimated, homogeneous[:, :2] / homogeneous[:, 2, None])
        self.assertEqual(source, FACE)
        with self.assertRaises(ValueError):
            initial_projector_quad(FACE, calibration([[1, 0, 2], [0, 1, 0], [0, 0, 1]]))

    def test_one_and_ten_pixel_nudges_use_projector_dimensions(self):
        for amount in (1, 10):
            result = moved_quad(FACE, 1920, 1080, amount, -amount, corner=0)
            self.assertAlmostEqual((result[0][0] - FACE[0][0]) * 1919, amount)
            self.assertAlmostEqual((result[0][1] - FACE[0][1]) * 1079, -amount)
            self.assertEqual(result[1:], FACE[1:])

    def test_whole_translation_scaling_and_boundary_rejection(self):
        moved = np.asarray(moved_quad(FACE, 100, 80, 5, 3))
        np.testing.assert_allclose(moved - FACE, np.tile([5 / 99, 3 / 79], (4, 1)))
        larger = np.asarray(moved_quad(FACE, 100, 80, scale=1.02))
        np.testing.assert_allclose(larger.mean(axis=0), [.5, .5])
        np.testing.assert_allclose(larger - [.5, .5], (np.asarray(FACE) - [.5, .5]) * 1.02)
        with self.assertRaises(ValueError):
            moved_quad(FACE, 100, 80, 100, 0)

    def test_expected_marker_centers_are_inset_correspondences(self):
        projected = [[.15, .2], [.82, .17], [.78, .88], [.22, .83]]
        expected = map_points(MARKER_UV, UNIT_QUAD, projected)
        recovered = map_points(expected, projected, UNIT_QUAD)
        np.testing.assert_allclose(recovered, MARKER_UV, atol=1e-6)
        self.assertFalse(np.allclose(expected, projected))

    def test_viewport_roundtrip_respects_crop_and_letterbox(self):
        viewport = Viewport((20, 10, 80, 70), (100, 80), (600, 400))
        for uv in ([.3, .3], [.5, .5], [.7, .7]):
            np.testing.assert_allclose(viewport.to_uv(*viewport.to_canvas(uv)), uv)
        self.assertIsNone(viewport.to_uv(0, 200), 'Letterbox clicks must not become camera pixels')

    def test_fixed_crops_stay_inside_source_bounds(self):
        mask = np.zeros((80, 100), bool); mask[1:10, 1:10] = True
        crop = fixed_crop(mask)
        self.assertTrue(0 <= crop[0] < crop[2] <= 100)
        self.assertTrue(0 <= crop[1] < crop[3] <= 80)
        self.assertGreaterEqual(crop[2] - crop[0], 48)
        zoom = projector_crop([[.45, .45], [.55, .45], [.55, .55], [.45, .55]], 1920, 1080)
        self.assertLess(zoom[2] - zoom[0], 1920)
        self.assertLess(zoom[3] - zoom[1], 1080)


class PlanarDraftTests(unittest.TestCase):
    def model(self, ready=False, initial=None):
        model = PlanarSurfaceModel(100, 80, calibration(), scene_packet(), initial)
        if ready:
            for point in FACE:
                model.add_point(point)
        return model

    def test_four_camera_points_create_plane_and_matching_initial_artwork(self):
        model = self.model()
        for index, point in enumerate(FACE):
            self.assertEqual(model.add_point(point), index + 1)
            self.assertEqual(model.complete(), index == 3)
        spec = model.settings[3]
        self.assertEqual(spec['plane'], {'camera_quad_uv': FACE, 'projector_quad_uv': FACE,
            'camera_size': [100, 80], 'projector_size': [100, 80]})
        self.assertEqual(spec['quad_uv'], FACE)
        self.assertEqual(model.changed_ids, {3})

    def test_hole_click_and_folded_fourth_point_do_not_partially_change_draft(self):
        model = self.model()
        with self.assertRaises(ValueError):
            model.add_point([.5, .5])
        self.assertEqual(model.points[3], [])
        for point in FACE[:3]:
            model.add_point(point)
        with self.assertRaises(ValueError):
            model.add_point([.85, .3])
        self.assertEqual(model.points[3], FACE[:3])
        self.assertNotIn(3, model.settings)

    def test_projector_adjustment_preserves_camera_front_face(self):
        model = self.model(ready=True)
        fixed_view = model.crops[3]
        model.nudge(3, 2, corner=0)
        self.assertEqual(model.settings[3]['plane']['camera_quad_uv'], FACE)
        self.assertEqual(model.settings[3]['quad_uv'], model.settings[3]['plane']['projector_quad_uv'])
        self.assertEqual(model.crops[3], fixed_view)

    def test_undo_and_reset_restore_exact_draft_and_change_tracking(self):
        original = self.model(ready=True).settings
        before = deepcopy(original)
        model = self.model(initial=original)
        model.nudge(4, 1)
        self.assertNotEqual(model.settings, before)
        self.assertEqual(original, before, 'Caller-owned saved settings must never be edited')
        self.assertTrue(model.undo())
        self.assertEqual(model.settings, before)
        self.assertEqual(model.changed_ids, set())
        model.begin_points()
        self.assertFalse(model.complete())
        model.reset()
        self.assertTrue(model.complete())
        self.assertEqual(model.settings, before)

    def test_optional_physical_dimensions_and_advanced_aspect(self):
        model = self.model(ready=True)
        before = model.settings[3]['aspect']
        self.assertFalse(model.set_dimensions('', ' '))
        self.assertEqual(model.settings[3]['aspect'], before)
        self.assertTrue(model.set_dimensions('12', '8'))
        self.assertEqual(model.settings[3]['aspect'], 1.5)
        model.set_aspect('1.25', 1)
        self.assertEqual(model.settings[3]['aspect'], 1.25)
        for width, height in (('', '8'), ('12', ''), ('0', '8'), ('-2', '8'), ('nan', '8'), ('12', '0')):
            with self.subTest(width=width, height=height), self.assertRaises(ValueError):
                model.set_dimensions(width, height)
        self.assertEqual(model.settings[3]['aspect'], 1.25)

    def test_new_session_or_changed_geometry_permanently_invalidates_editor(self):
        for packet in (scene_packet(session='new'), scene_packet(held=False), None):
            with self.subTest(packet=packet):
                model = self.model(ready=True)
                self.assertFalse(model.check_packet(packet))
                self.assertTrue(model.invalidated)
                self.assertFalse(model.check_packet(scene_packet()))
                with self.assertRaises(ValueError):
                    model.nudge(1, 0)

    def test_saved_face_outside_current_object_requires_new_points_even_after_reset(self):
        settings = self.model(ready=True).settings
        settings[3]['plane']['camera_quad_uv'] = [[.01, .01], [.05, .01], [.05, .05], [.01, .05]]
        model = self.model(initial=settings)
        self.assertFalse(model.complete())
        model.reset()
        self.assertFalse(model.complete())


class PlanarControllerTests(unittest.TestCase):
    def editor(self):
        editor = PlanarSurfaceEditor.__new__(PlanarSurfaceEditor)
        editor.model = PlanarSurfaceModel(100, 80, calibration(), scene_packet())
        for point in FACE:
            editor.model.add_point(point)
        editor.settings = editor.model.settings
        editor.width, editor.height = 100, 80
        editor.observation_dir = Path('unused-live-folder')
        editor.closed, editor.applied = False, False
        editor.observation_ready = False
        editor._manual_pause = False
        editor._last_read = -float('inf')
        editor._image = None
        editor.mode = 'markers'
        editor.root = Mock()
        editor.tk = SimpleNamespace(TclError=RuntimeError)
        editor.camera_status, editor.message = Mock(), Mock()
        editor._refresh_points, editor._draw_camera, editor._draw_projector = Mock(), Mock(), Mock()
        return editor

    def observation(self, session='first'):
        return (np.zeros((80, 100, 3), np.uint8), {'session_id': session, 'sequence': 7, 'width': 100, 'height': 80})

    def test_mousewheel_scrolls_only_controls_descendants(self):
        editor = self.editor()
        editor.controls_frame = SimpleNamespace(master=editor.root)
        editor.controls_canvas = Mock()
        entry = SimpleNamespace(master=SimpleNamespace(master=editor.controls_frame))
        self.assertEqual(editor._scroll_controls(SimpleNamespace(widget=entry, delta=-120)), 'break')
        editor.controls_canvas.yview_scroll.assert_called_once_with(3, 'units')
        editor.controls_canvas.yview_scroll.reset_mock()
        camera_widget = SimpleNamespace(master=None)
        self.assertIsNone(editor._scroll_controls(SimpleNamespace(widget=camera_widget, delta=-120)))
        editor.controls_canvas.yview_scroll.assert_not_called()

    def test_small_wheel_deltas_and_linux_wheel_buttons_remain_usable(self):
        editor = self.editor()
        editor.controls_frame = SimpleNamespace(master=None)
        editor.controls_canvas = Mock()
        for event, expected in ((SimpleNamespace(widget=editor.controls_frame, delta=30), -3),
                                (SimpleNamespace(widget=editor.controls_frame, num=4), -3),
                                (SimpleNamespace(widget=editor.controls_frame, num=5), 3)):
            editor.controls_canvas.yview_scroll.reset_mock()
            self.assertEqual(editor._scroll_controls(event), 'break')
            editor.controls_canvas.yview_scroll.assert_called_once_with(expected, 'units')

    def test_fresh_original_frame_enables_selected_target_preview_without_nested_tk_update(self):
        editor = self.editor()
        frame, metadata = self.observation()
        with patch('live_camera_feed.read_observation', return_value=(frame, metadata)):
            editor.update(scene_packet(), now=1.)
        self.assertTrue(editor.observation_ready)
        self.assertEqual(set(editor.preview_settings), {3})
        self.assertEqual(editor.preview_settings[3]['mode'], 'markers')
        self.assertEqual(editor.settings[3]['mode'], 'grid')
        editor.root.update.assert_not_called()
        editor.root.update_idletasks.assert_not_called()
        np.testing.assert_array_equal(frame, np.zeros_like(frame))

    def test_stale_or_wrong_session_observation_clears_image_and_blacks_output(self):
        for result in (ValueError('stale observation'), self.observation(session='other')):
            with self.subTest(result=type(result).__name__):
                editor = self.editor()
                editor.observation_ready = True
                editor._image = np.ones((80, 100, 3), np.uint8)
                kwargs = {'side_effect': result} if isinstance(result, Exception) else {'return_value': result}
                with patch('live_camera_feed.read_observation', **kwargs):
                    editor.update(scene_packet(), now=1.)
                self.assertFalse(editor.observation_ready)
                self.assertIsNone(editor._image)
                self.assertEqual(editor.preview_settings, {})

    def test_dimension_mismatch_and_incomplete_face_cannot_preview(self):
        editor = self.editor()
        frame, metadata = self.observation(); metadata['width'] = 200
        with patch('live_camera_feed.read_observation', return_value=(frame, metadata)):
            editor.update(scene_packet(), now=1.)
        self.assertEqual(editor.preview_settings, {})
        editor.observation_ready = True
        editor.model.begin_points()
        self.assertEqual(editor.preview_settings, {})

    def test_apply_only_after_fresh_observation_and_keeps_it_for_owner_commit(self):
        editor = self.editor()
        editor.apply()
        self.assertFalse(editor.applied)
        self.assertFalse(editor.closed)
        editor.observation_ready = True
        editor.mode = 'media'
        editor.apply()
        self.assertTrue(editor.applied)
        self.assertTrue(editor.closed)
        self.assertTrue(editor.observation_ready)
        self.assertEqual(editor.settings[3]['mode'], 'grid')
        editor.root.destroy.assert_called_once()

    def test_cancel_never_commits_and_geometry_change_blocks_apply(self):
        editor = self.editor()
        editor.observation_ready = True
        editor.close()
        self.assertFalse(editor.applied)
        self.assertEqual(editor.preview_settings, {})
        editor = self.editor()
        editor.observation_ready = True
        editor.update(scene_packet(session='new'), now=1.)
        editor.apply()
        self.assertFalse(editor.applied)
        self.assertTrue(editor.model.invalidated)
        self.assertEqual(editor.preview_settings, {})


if __name__ == '__main__':
    unittest.main()

"""Geometry and UI persistence tests, without a projector or camera connection."""
import json
from contextlib import redirect_stderr
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_calibrate import CalibrationUI, PROJECTOR_POINTS_UV, fit_calibration, parse_args, main
from rgb_camera import RGBFrame
from projection_render import marker_points_from_box, validate_calibration


SIZE = [640, 480]
OUTPUT = [1280, 720]


def apply_homography(points, matrix):
    values = np.column_stack((points, np.ones(len(points)))) @ np.asarray(matrix).T
    return values[:, :2] / values[:, 2, None]


class CalibrationFitTests(unittest.TestCase):
    def test_local_affine_accepts_small_measured_patch_with_explicit_scope(self):
        pixels = np.array([[630., 390.], [645., 390.], [645., 430.], [630., 430.]])
        destination = marker_points_from_box((.485, .8, .515, .9))
        with self.assertRaisesRegex(ValueError, 'too little'):
            fit_calibration(pixels, [1280, 720], OUTPUT, destination)
        result = fit_calibration(pixels, [1280, 720], OUTPUT, destination, local_affine=True)
        self.assertEqual(result['method'], 'manual_four_point_local_affine')
        self.assertEqual(result['scope'], 'local_approximation')
        np.testing.assert_allclose(result['support_polygon_uv'], pixels / [1279, 719])
        np.testing.assert_allclose(np.asarray(result['homography_camera_to_projector'])[2], [0., 0., 1.])
        np.testing.assert_allclose(apply_homography(result['source_points_uv'], result['homography_camera_to_projector']), destination, atol=1e-12)
        self.assertFalse(result['quality']['accuracy_verified'])

    def test_local_affine_records_nonzero_residual_and_rejects_bad_correspondences(self):
        pixels = np.array([[630., 390.], [645., 390.], [645., 430.], [630., 430.]])
        destination = np.array(marker_points_from_box((.485, .8, .515, .9)))
        destination[2, 0] += .004
        result = fit_calibration(pixels, [1280, 720], OUTPUT, destination, local_affine=True)
        self.assertGreater(result['quality']['fit_max_error_projector_px'], 0)
        self.assertLess(result['quality']['fit_max_error_projector_px'], 5)
        destination[2, 0] += .03
        with self.assertRaisesRegex(ValueError, 'residual'):
            fit_calibration(pixels, [1280, 720], OUTPUT, destination, local_affine=True)

    def test_local_affine_still_rejects_short_edges_crossings_and_small_area(self):
        destination = marker_points_from_box((.485, .8, .515, .9))
        for pixels in ([[[100, 100], [107, 100], [107, 140], [100, 140]],
                        [[100, 100], [120, 140], [120, 100], [100, 140]],
                        [[100, 100], [110, 100], [110, 105], [100, 105]]]):
            with self.subTest(pixels=pixels), self.assertRaises(ValueError):
                fit_calibration(pixels, [1280, 720], OUTPUT, destination, local_affine=True)

    def test_identity_mapping_retains_normalized_coordinates_and_size(self):
        pixels = PROJECTOR_POINTS_UV * (np.array(SIZE) - 1)
        result = fit_calibration(pixels, SIZE, OUTPUT)
        np.testing.assert_allclose(result['homography_camera_to_projector'], np.eye(3), atol=1e-12)
        self.assertEqual(result['schema'], 'gemini_projector_calibration')
        self.assertEqual(result['camera_size'], SIZE)
        self.assertEqual(result['projector_size'], OUTPUT)
        self.assertTrue(result['coords_top_left'])
        self.assertFalse(result['quality']['accuracy_verified'])

    def test_known_perspective_mapping_recovers_four_markers_and_interior_point(self):
        known = np.array([[1.1, .03, -.05], [.02, 1.12, -.04], [.04, -.02, 1.]])
        source_uv = apply_homography(PROJECTOR_POINTS_UV, np.linalg.inv(known))
        result = fit_calibration(source_uv * (np.array(SIZE) - 1), SIZE, OUTPUT)
        fitted = result['homography_camera_to_projector']
        np.testing.assert_allclose(fitted, known, atol=1e-12)
        np.testing.assert_allclose(apply_homography(source_uv, fitted), PROJECTOR_POINTS_UV, atol=1e-12)
        point = [[.5, .5]]
        np.testing.assert_allclose(apply_homography(point, fitted), apply_homography(point, known), atol=1e-12)
        self.assertLess(result['quality']['fit_max_error_projector_px'], 1e-8)

    def test_compact_correspondences_recover_known_mapping_and_render_contract(self):
        output_points = np.array(marker_points_from_box((.35, .65, .65, .85)))
        known = np.array([[.9, .02, .02], [.01, 1.05, -.03], [.02, -.01, 1.]])
        source_uv = apply_homography(output_points, np.linalg.inv(known))
        result = fit_calibration(source_uv * (np.array(SIZE) - 1), SIZE, OUTPUT,
                                 projector_points_uv=output_points)
        np.testing.assert_allclose(result['homography_camera_to_projector'], known, atol=1e-12)
        np.testing.assert_allclose(result['projector_points_uv'], output_points)
        np.testing.assert_allclose(apply_homography([[.5, .75]], result['homography_camera_to_projector']),
                                   apply_homography([[.5, .75]], known), atol=1e-12)
        self.assertEqual(validate_calibration(result, SIZE, OUTPUT), result)

    def test_invalid_custom_projector_correspondences_are_rejected(self):
        pixels = PROJECTOR_POINTS_UV * (np.array(SIZE) - 1)
        for points in ([], [[.1, .1]] * 3,
                       [[.1, .1], [.9, .9], [.9, .1], [.1, .9]],
                       [[.1, .1], [.9, .1], [.9, float('nan')], [.1, .9]],
                       [[.1, .1], [1.1, .1], [.9, .9], [.1, .9]]):
            with self.subTest(points=points), self.assertRaises(ValueError):
                fit_calibration(pixels, SIZE, OUTPUT, projector_points_uv=points)

    def test_cli_marker_box_is_explicit_and_invalid_boxes_are_refused(self):
        args = parse_args(['--marker-box', '.35', '.65', '.65', '.85'])
        np.testing.assert_allclose(args.marker_box, [.35, .65, .65, .85])
        for values in (['.8', '.2', '.1', '.9'], ['.1', '.2', '.11', '.9'],
                       ['.1', 'nan', '.9', '.8'], ['.1', '.2', '.9', '1.1']):
            with self.subTest(values=values), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(['--marker-box', *values])

    def test_invalid_counts_nonfinite_and_outside_points_are_rejected(self):
        valid = PROJECTOR_POINTS_UV * (np.array(SIZE) - 1)
        outside, nonfinite = valid.copy(), valid.copy()
        outside[0] = [-1, 20]
        nonfinite[0, 0] = np.nan
        for points in ([], valid[:3], np.vstack([valid, valid[0]]), outside, nonfinite):
            with self.subTest(points=points), self.assertRaises(ValueError):
                fit_calibration(points, SIZE, OUTPUT)

    def test_crossing_collinear_and_tiny_correspondences_are_rejected(self):
        for points in (
            [[60, 60], [550, 400], [550, 60], [60, 400]],
            [[50, 100], [100, 100], [150, 100], [200, 100]],
            [[100, 100], [104, 100], [104, 104], [100, 104]],
            [[100, 100], [105, 101], [120, 102], [100, 101]],
        ):
            with self.subTest(points=points), self.assertRaises(ValueError):
                fit_calibration(points, SIZE, OUTPUT)

    def test_projective_horizon_inside_camera_image_is_rejected(self):
        horizon_matrix = np.array([[1., 0., 0.], [0., 1., 0.], [-2., 0., 1.]])
        source_uv = apply_homography(PROJECTOR_POINTS_UV, np.linalg.inv(horizon_matrix))
        with self.assertRaisesRegex(ValueError, 'horizon'):
            fit_calibration(source_uv * (np.array(SIZE) - 1), SIZE, OUTPUT)

    def test_dimension_validation_refuses_noninteger_or_unusable_coordinates(self):
        pixels = PROJECTOR_POINTS_UV * (np.array(SIZE) - 1)
        for size in ([640, 1], [True, 480], [640., 480], [640, 480, 3], [9000, 480]):
            with self.subTest(size=size), self.assertRaises(ValueError):
                fit_calibration(pixels, size, OUTPUT)


class CalibrationUITests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / '투사 보정' / 'plane.json'

    def ui(self, *, overwrite=False):
        argv = ['--output', str(self.path), '--view-width', '320']
        if overwrite:
            argv.append('--overwrite')
        ui = CalibrationUI(parse_args(argv))
        ui.update_frame(RGBFrame(np.full((480, 640, 3), 50, np.uint8),
                                 {'source': 'synthetic_calibration_test', 'frame_index': 7}))
        ui.render()
        return ui

    def click_all(self, ui):
        for x, y in ((48, 36), (272, 36), (272, 204), (48, 204)):
            ui.mouse(cv2.EVENT_LBUTTONDOWN, x, y, 0, None)

    def click_button(self, ui, name):
        rect, _key, _enabled = ui.buttons[name]
        ui.mouse(cv2.EVENT_LBUTTONDOWN, (rect[0] + rect[2]) // 2,
                 (rect[1] + rect[3]) // 2, 0, None)

    def test_mouse_controls_queue_actions_without_creating_camera_points(self):
        ui = self.ui()
        self.click_button(ui, 'freeze')
        self.assertEqual(ui.points, [])
        self.assertEqual(ui.pending_key, 32)
        ui.handle_key(ui.pending_key)
        ui.pending_key = None
        ui.render()
        self.assertTrue(ui.frozen)
        self.click_all(ui)
        ui.render()
        self.click_button(ui, 'undo')
        self.assertEqual(ui.pending_key, 8)
        ui.handle_key(ui.pending_key)
        self.assertEqual(len(ui.points), 3)
        ui.render()
        ui.pending_key = None
        self.click_button(ui, 'save')
        self.assertIsNone(ui.pending_key)
        self.assertFalse(self.path.exists())

    def test_save_button_requires_valid_points_and_uses_existing_save_validation(self):
        ui = self.ui()
        ui.handle_key(32)
        ui.points = [(100, 100), (200, 200), (200, 100), (100, 200)]
        ui.render()
        self.assertFalse(ui.buttons['save'][2])
        self.click_button(ui, 'save')
        self.assertIsNone(ui.pending_key)
        ui.points = []
        self.click_all(ui)
        ui.render()
        self.assertTrue(ui.buttons['save'][2])
        self.click_button(ui, 'save')
        self.assertTrue(ui.return_after_save)
        self.assertEqual(ui.handle_key(ui.pending_key), self.path)
        result = json.loads(self.path.read_text(encoding='utf-8'))
        np.testing.assert_allclose(result['source_points_uv'], np.array(ui.points) / [639, 479])

    def test_cancel_button_queues_quit_without_saving(self):
        ui = self.ui()
        self.click_button(ui, 'cancel')
        self.assertEqual(ui.pending_key, ord('q'))
        self.assertFalse(self.path.exists())
        self.assertEqual(ui.points, [])

    def test_click_requires_frozen_frame_and_maps_scaled_display_to_original(self):
        ui = self.ui()
        self.click_all(ui)
        self.assertEqual(ui.points, [])
        ui.handle_key(32)
        self.click_all(ui)
        self.assertEqual(ui.points, [(96, 72), (544, 72), (544, 408), (96, 408)])
        ui.mouse(cv2.EVENT_LBUTTONDOWN, 400, 50, 0, None)
        self.assertEqual(len(ui.points), 4)
        ui.update_frame(RGBFrame(np.full((480, 640, 3), 255, np.uint8), {'frame_index': 8}))
        self.assertEqual(ui.frame.metadata['frame_index'], 7)
        self.assertTrue(np.all(ui.frame.color_bgr == 50))
        self.assertEqual(ui.render().dtype, np.uint8)

    def test_magnified_crop_clicks_remain_full_camera_pixels_and_save_full_image(self):
        args = parse_args(['--output', str(self.path), '--view-width', '400',
                           '--view-crop', '200', '100', '100', '120', '--local-affine',
                           '--marker-box', '.485', '.8', '.515', '.9'])
        ui = CalibrationUI(args)
        original = np.full((480, 640, 3), 50, np.uint8)
        ui.update_frame(RGBFrame(original, {'frame_index': 7}))
        ui.handle_key(32)
        ui.render()
        for x, y in ((80, 80), (160, 80), (160, 240), (80, 240)):
            ui.mouse(cv2.EVENT_LBUTTONDOWN, x, y, 0, None)
        self.assertEqual(ui.points, [(220, 120), (240, 120), (240, 160), (220, 160)])
        ui.save()
        result = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(result['camera_size'], [640, 480])
        self.assertEqual(result['scope'], 'local_approximation')
        raw = cv2.imdecode(np.fromfile(self.path.parent / result['camera_image'], np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(raw, original)
        np.testing.assert_allclose(result['support_polygon_uv'], np.array(ui.points) / [639, 479])

    def test_crop_outside_frame_is_rejected_without_changing_saved_geometry(self):
        ui = self.ui()
        ui.args.view_crop = [600, 400, 100, 100]
        with self.assertRaisesRegex(ValueError, 'within'):
            ui.render()
        self.assertEqual(ui.frame.color_bgr.shape, (480, 640, 3))
        for crop in (['-1', '0', '50', '50'], ['0', '0', '0', '50']):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                parse_args(['--view-crop', *crop])

    def test_undo_reset_and_resume_clear_only_intended_correspondences(self):
        ui = self.ui()
        ui.handle_key(32)
        self.click_all(ui)
        ui.handle_key(8)
        self.assertEqual(len(ui.points), 3)
        ui.handle_key(ord('r'))
        self.assertEqual(ui.points, [])
        self.assertTrue(ui.frozen)
        self.click_all(ui)
        self.assertEqual(ui.handle_key(32), 'resumed')
        self.assertEqual(ui.points, [])
        self.assertFalse(ui.frozen)
        self.assertIsNone(ui.frame)

    def test_save_persists_matching_frame_marker_geometry_and_readable_review(self):
        ui = self.ui()
        ui.handle_key(32)
        self.click_all(ui)
        self.assertEqual(ui.save(), self.path)
        result = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(result['camera']['frame_index'], 7)
        np.testing.assert_allclose(result['source_points_uv'], np.array(ui.points) / [639, 479])
        np.testing.assert_allclose(apply_homography(result['source_points_uv'], result['homography_camera_to_projector']), PROJECTOR_POINTS_UV)
        raw = cv2.imdecode(np.fromfile(self.path.parent / result['camera_image'], np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(raw, ui.frame.color_bgr)
        review = cv2.imdecode(np.fromfile(self.path.parent / result['review_image'], np.uint8), cv2.IMREAD_COLOR)
        self.assertGreater(review.shape[1], ui.view_width)

    def test_ui_saves_the_custom_projector_marker_positions_with_its_fit(self):
        box = [.35, .65, .65, .85]
        args = parse_args(['--output', str(self.path), '--marker-box', *map(str, box)])
        ui = CalibrationUI(args)
        ui.update_frame(RGBFrame(np.full((480, 640, 3), 50, np.uint8), {'source': 'synthetic_custom_markers'}))
        ui.frozen = True
        ui.points = [(200, 260), (400, 260), (400, 400), (200, 400)]
        ui.save()
        result = json.loads(self.path.read_text(encoding='utf-8'))
        expected = marker_points_from_box(box)
        np.testing.assert_allclose(result['projector_points_uv'], expected)
        np.testing.assert_allclose(apply_homography(result['source_points_uv'], result['homography_camera_to_projector']), expected)
        self.assertEqual(validate_calibration(result, SIZE, OUTPUT), result)

    def test_existing_record_is_not_overwritten_without_explicit_option(self):
        ui = self.ui()
        ui.handle_key(32)
        self.click_all(ui)
        ui.save()
        before = self.path.read_bytes()
        images = sorted(self.path.parent.glob('*.png'))
        with self.assertRaises(FileExistsError):
            ui.save()
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(sorted(self.path.parent.glob('*.png')), images)

    def test_failed_overwrite_preserves_previous_record_and_allows_retry(self):
        ui = self.ui(overwrite=True)
        ui.handle_key(32)
        self.click_all(ui)
        ui.save()
        original = self.path.read_bytes()
        ui.points[0] = (100, 75)
        with patch('projection_calibrate.os.replace', side_effect=OSError('unavailable disk')):
            with self.assertRaises(OSError):
                ui.save()
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(list(self.path.parent.glob('.calibration-*.tmp')), [])
        ui.save()
        self.assertNotEqual(self.path.read_bytes(), original)

    def test_static_image_stays_fixed_and_incomplete_fit_cannot_save(self):
        ui = self.ui()
        with self.assertRaises(ValueError):
            ui.save()
        ui.static = ui.frozen = True
        ui.handle_key(32)
        self.assertTrue(ui.frozen)
        self.assertIsNotNone(ui.frame)
        with self.assertRaises(ValueError):
            ui.save()
        self.assertFalse(self.path.exists())


class CalibrationLifecycleTests(unittest.TestCase):
    def test_keyboard_cancel_takes_priority_over_queued_save_button(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'input.png'
            cv2.imencode('.png', np.zeros((80, 100, 3), np.uint8))[1].tofile(str(image))
            fake_ui = Mock()
            fake_ui.pending_key = ord('s')
            fake_ui.return_after_save = True
            fake_ui.frame = RGBFrame(np.zeros((80, 100, 3), np.uint8))
            fake_ui.render.return_value = fake_ui.frame.color_bgr
            with patch('projection_calibrate.CalibrationUI', return_value=fake_ui), \
                 patch('projection_calibrate.cv2.namedWindow'), \
                 patch('projection_calibrate.cv2.setMouseCallback'), \
                 patch('projection_calibrate.cv2.imshow'), \
                 patch('projection_calibrate.cv2.waitKey', return_value=27), \
                 patch('projection_calibrate.cv2.destroyAllWindows'):
                self.assertEqual(main(['--image', str(image)]), 0)
            fake_ui.handle_key.assert_not_called()

    def test_mouse_save_request_closes_after_save_without_cli_exit_flag(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'input.png'
            cv2.imencode('.png', np.zeros((80, 100, 3), np.uint8))[1].tofile(str(image))
            fake_ui = Mock()
            fake_ui.pending_key = ord('s')
            fake_ui.return_after_save = True
            fake_ui.frame = RGBFrame(np.zeros((80, 100, 3), np.uint8))
            fake_ui.render.return_value = fake_ui.frame.color_bgr
            fake_ui.handle_key.return_value = Path(directory) / 'saved.json'
            with patch('projection_calibrate.CalibrationUI', return_value=fake_ui), \
                 patch('projection_calibrate.cv2.namedWindow'), \
                 patch('projection_calibrate.cv2.setMouseCallback'), \
                 patch('projection_calibrate.cv2.imshow'), \
                 patch('projection_calibrate.cv2.waitKey', return_value=-1), \
                 patch('projection_calibrate.cv2.getWindowProperty', return_value=1), \
                 patch('projection_calibrate.cv2.destroyAllWindows') as close:
                self.assertEqual(main(['--image', str(image)]), 0)
            fake_ui.handle_key.assert_called_once_with(ord('s'))
            self.assertIsNone(fake_ui.pending_key)
            close.assert_called_once()

    def test_exit_on_save_closes_output_after_successful_save(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'input.png'
            cv2.imencode('.png', np.zeros((80, 100, 3), np.uint8))[1].tofile(str(image))
            fake_ui = Mock()
            fake_ui.frame = RGBFrame(np.zeros((80, 100, 3), np.uint8))
            fake_ui.render.return_value = fake_ui.frame.color_bgr
            fake_ui.handle_key.return_value = Path(directory) / 'saved.json'
            with patch('projection_calibrate.CalibrationUI', return_value=fake_ui), \
                 patch('projection_calibrate.cv2.namedWindow'), \
                 patch('projection_calibrate.cv2.setMouseCallback'), \
                 patch('projection_calibrate.cv2.imshow'), \
                 patch('projection_calibrate.cv2.waitKey', return_value=ord('s')), \
                 patch('projection_calibrate.cv2.getWindowProperty', return_value=1), \
                 patch('projection_calibrate.cv2.destroyAllWindows') as close:
                self.assertEqual(main(['--image', str(image), '--exit-on-save']), 0)
            fake_ui.handle_key.assert_called_once_with(ord('s'))
            close.assert_called_once()

    def test_stop_file_exits_without_opening_saved_image_window(self):
        with tempfile.TemporaryDirectory() as directory:
            image = Path(directory) / 'input.png'
            stop = Path(directory) / 'stop'
            cv2.imencode('.png', np.zeros((80, 100, 3), np.uint8))[1].tofile(str(image))
            stop.touch()
            with patch('projection_calibrate.cv2.namedWindow') as open_window:
                self.assertEqual(main(['--image', str(image), '--stop-file', str(stop)]), 0)
            open_window.assert_not_called()


if __name__ == '__main__':
    unittest.main()

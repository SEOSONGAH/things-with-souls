"""Manual experiment integration; all listening ratings here are simulated tests.

Use a calibrated synthetic depth plane and detector double. These tests verify
which measurements are attached to ratings, not real acoustic performance.
"""
from collections import Counter
from copy import deepcopy
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import AutoAimUI, parse_args
from auto_segment import DetectedObject
from rgb_camera import RGBFrame
from rgbd_io import load_rgbd
from test_rgbd_app import Detector, detection, plane_frame


class TwoObjectDetector(Detector):
    def predict(self, color):
        self.calls += 1
        small = np.zeros(color.shape[:2], np.uint8)
        small[20:100, 8:32] = 255
        return [detection(), DetectedObject(small, (8, 20, 32, 100), 73, 'book', .8)]


class ExperimentAppTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output = Path(self.directory.name) / 'simulated_listening_tests'

    def make_ui(self, *, repeats=3, seed=23, frame=None, detector=None):
        args = parse_args(['--headless', '--no-refine', '--output', str(self.output),
                           '--experiment-repeats', str(repeats),
                           '--experiment-seed', str(seed),
                           '--note', 'SIMULATED TEST RATINGS: not a listening experiment'])
        detector = detector or Detector()
        ui = AutoAimUI(args, detector)
        ui.analyze(plane_frame(index=7) if frame is None else frame)
        return ui, detector

    def start(self, ui):
        ui.handle_key(ord('e'))
        self.assertIsNotNone(ui.experiment, ui.message)
        self.assertTrue(ui.experiment.active, ui.message)
        self.assertEqual(ui.experiment_stage, 'aim')
        self.assertEqual(ui.selected, ui.experiment.current_candidate)
        return ui.experiment

    def read_record(self, ui):
        return json.loads((ui.experiment.folder / 'experiment.json').read_text(encoding='utf-8'))

    def draft_rating(self, ui, source='1', voice='4', clarity='5'):
        ui.handle_key(13)
        self.assertEqual(ui.experiment_stage, 'source')
        ui.handle_key(ord(source))
        self.assertEqual(ui.experiment_stage, 'object_voice')
        ui.handle_key(ord(voice))
        self.assertEqual(ui.experiment_stage, 'clarity')
        ui.handle_key(ord(clarity))
        self.assertEqual(ui.experiment_stage, 'review')

    def test_start_freezes_frame_object_candidates_and_settings(self):
        ui, detector = self.make_ui(detector=TwoObjectDetector())
        original_id = ui.selected_id
        original_candidates = deepcopy(ui.target.candidates)
        original_measurements = {name: value.to_dict() for name, value in
                                 ui.depth_estimates[original_id].items()}
        original_settings = (ui.row_fraction, ui.inset)
        experiment = self.start(ui)
        original_selected = ui.selected
        order = self.read_record(ui)['order']

        # These controls normally change the frame, selected object or geometry.
        for key in [32, 9, ord('t'), ord('['), ord(']'), ord('j'), ord('k'),
                    ord('1'), ord('2'), ord('3'), ord('e')]:
            ui.handle_key(key)
        ui.render()
        ui.mouse(cv2.EVENT_LBUTTONDOWN, 20, 60, 0, None)
        ui.analyze(plane_frame(z=2., index=8))

        self.assertTrue(ui.frozen)
        self.assertEqual(detector.calls, 1)
        self.assertEqual(ui.selected_id, original_id)
        self.assertEqual(ui.selected, original_selected)
        self.assertEqual(ui.target.candidates, original_candidates)
        self.assertEqual((ui.row_fraction, ui.inset), original_settings)
        self.assertEqual(ui.frame.metadata['color_frame_index'], 7)
        self.assertEqual(self.read_record(ui)['order'], order)
        self.assertIs(ui.experiment, experiment)
        self.assertEqual({name: value.to_dict() for name, value in
                          ui.depth_estimates[original_id].items()}, original_measurements)

    def test_review_commits_rating_with_correct_frozen_candidate_measurement(self):
        ui, _ = self.make_ui()
        expected = {name: value.to_dict() for name, value in
                    ui.depth_estimates[ui.selected_id].items()}
        session = self.start(ui)
        candidate = session.current_candidate
        self.draft_rating(ui, source='2', voice='3', clarity='4')
        self.assertEqual(session.current_index, 0)
        self.assertEqual(self.read_record(ui)['trials'], [])

        ui.handle_key(13)
        record = self.read_record(ui)
        trial = record['trials'][0]
        self.assertEqual(trial['candidate'], candidate)
        self.assertEqual(trial['measurement'], expected[candidate])
        self.assertEqual(trial['perceived_source'], 'speaker')
        self.assertEqual(trial['object_voice_rating'], 3)
        self.assertEqual(trial['clarity_rating'], 4)
        self.assertEqual(trial['speaker_actuation'], 'manual')
        self.assertEqual(ui.experiment_stage, 'aim')
        self.assertEqual(session.current_index, 1)
        self.assertEqual(ui.selected, session.current_candidate)
        replay = load_rgbd(session.folder)
        np.testing.assert_array_equal(replay.points_m, ui.frame.points_m)
        self.assertEqual(replay.metadata['color_frame_index'], 7)

    def test_backspace_allows_rating_correction_without_early_commit(self):
        ui, _ = self.make_ui()
        self.start(ui)
        self.draft_rating(ui, source='1', voice='2', clarity='3')
        ui.handle_key(8)
        self.assertEqual(ui.experiment_stage, 'clarity')
        ui.handle_key(8)
        self.assertEqual(ui.experiment_stage, 'object_voice')
        ui.handle_key(8)
        self.assertEqual(ui.experiment_stage, 'source')
        ui.handle_key(ord('4'))
        ui.handle_key(ord('5'))
        ui.handle_key(ord('1'))
        self.assertEqual(self.read_record(ui)['trials'], [])
        ui.handle_key(13)
        trial = self.read_record(ui)['trials'][0]
        self.assertEqual(trial['perceived_source'], 'unclear')
        self.assertEqual(trial['object_voice_rating'], 5)
        self.assertEqual(trial['clarity_rating'], 1)

    def test_nine_trials_are_balanced_and_save_every_rating_once(self):
        ui, _ = self.make_ui()
        session = self.start(ui)
        self.assertEqual(session.total, 9)
        presented = []
        for index in range(9):
            presented.append(session.current_candidate)
            self.draft_rating(ui, source='3', voice='4', clarity='5')
            ui.handle_key(13)
            self.assertEqual(len(self.read_record(ui)['trials']), index + 1)
        self.assertEqual(Counter(presented), {'L': 3, 'C': 3, 'R': 3})
        for offset in range(0, 9, 3):
            self.assertEqual(set(presented[offset:offset + 3]), {'L', 'C', 'R'})
        self.assertFalse(session.active)
        self.assertTrue(session.completed)
        self.assertEqual(ui.experiment_stage, 'done')
        self.assertEqual(self.read_record(ui)['status'], 'completed')
        ui.handle_key(13)
        self.assertEqual(len(self.read_record(ui)['trials']), 9)

    def test_invalid_depth_and_missing_normal_remain_explicit_in_saved_trial(self):
        frame = plane_frame()
        frame.points_m[60, 79] = np.nan
        frame.depth_m[60, 79] = np.nan
        ui, _ = self.make_ui(repeats=1, frame=frame)
        self.start(ui)
        while ui.experiment.current_candidate != 'C':
            ui.handle_key(ord('f'))
        self.draft_rating(ui)
        ui.handle_key(13)
        center = next(trial for trial in self.read_record(ui)['trials']
                      if trial['candidate'] == 'C')
        measured = center['measurement']
        self.assertFalse(measured['depth_valid'])
        self.assertFalse(measured['normal_valid'])
        self.assertIsNone(measured['point_m'])
        self.assertIsNone(measured['normal'])
        self.assertEqual(measured['pixel'], [79, 60])

    def test_abort_and_restart_preserve_partial_session_without_overwrite(self):
        ui, _ = self.make_ui(repeats=1)
        session = self.start(ui)
        candidate = session.current_candidate
        ui.handle_key(ord('f'))
        ui.handle_key(ord('x'))
        first_path = session.folder / 'experiment.json'
        first_content = first_path.read_bytes()
        record = json.loads(first_content)
        self.assertEqual(record['status'], 'aborted')
        self.assertEqual(len(record['trials']), 1)
        self.assertEqual(record['trials'][0]['status'], 'skipped')
        self.assertEqual(record['trials'][0]['candidate'], candidate)
        self.assertIsNone(record['trials'][0]['object_voice_rating'])
        self.assertIsNone(record['trials'][0]['clarity_rating'])
        self.assertEqual(ui.experiment_stage, 'done')

        replacement = self.start(ui)
        self.assertNotEqual(replacement.folder, session.folder)
        self.assertEqual(first_path.read_bytes(), first_content)
        self.assertEqual(self.read_record(ui)['trials'], [])

    def test_close_marks_interrupted_and_keeps_only_confirmed_ratings(self):
        ui, _ = self.make_ui()
        self.start(ui)
        self.draft_rating(ui)
        ui.handle_key(13)
        self.draft_rating(ui, voice='1', clarity='2')
        ui.close_experiment()
        record = self.read_record(ui)
        self.assertEqual(record['status'], 'interrupted')
        self.assertEqual(len(record['trials']), 1)
        self.assertFalse(ui.experiment.active)
        # Closing twice does not overwrite the terminal session or invent ratings.
        original = (ui.experiment.folder / 'experiment.json').read_bytes()
        ui.close_experiment()
        self.assertEqual((ui.experiment.folder / 'experiment.json').read_bytes(), original)

    def test_failed_confirm_keeps_review_and_same_candidate_for_safe_retry(self):
        ui, _ = self.make_ui()
        session = self.start(ui)
        self.draft_rating(ui, source='2', voice='3', clarity='4')
        candidate, ratings = session.current_candidate, dict(ui.experiment_ratings)
        record_path = session.folder / 'experiment.json'
        before = record_path.read_bytes()
        with patch('manual_experiment._write_json_atomic', side_effect=OSError('test disk failure')):
            with self.assertRaises(OSError):
                ui.handle_key(13)
        self.assertEqual(ui.experiment_stage, 'review')
        self.assertEqual(ui.experiment_ratings, ratings)
        self.assertEqual(session.current_candidate, candidate)
        self.assertEqual(ui.selected, candidate)
        self.assertEqual(record_path.read_bytes(), before)
        ui.handle_key(13)
        saved = self.read_record(ui)
        self.assertEqual(len(saved['trials']), 1)
        self.assertEqual(saved['trials'][0]['candidate'], candidate)
        self.assertEqual(saved['trials'][0]['perceived_source'], 'speaker')
        self.assertEqual(ui.experiment_stage, 'aim')

    def test_rgb_only_input_cannot_start_3d_experiment(self):
        frame = plane_frame()
        ui, _ = self.make_ui(frame=RGBFrame(frame.color_bgr, {'source': 'test_rgb', 'depth_used': False}))
        ui.handle_key(ord('e'))
        self.assertIsNone(ui.experiment)
        self.assertEqual(list(self.output.glob('**/experiment.json')), [])
        self.assertEqual(ui.depth_estimates, {})

    def test_visual_modes_and_save_do_not_change_experiment_or_create_extra_capture(self):
        ui, _ = self.make_ui()
        session = self.start(ui)
        candidate = session.current_candidate
        before = sorted(self.output.glob('**/candidates.json'))
        ui.handle_key(ord('d'))
        self.assertTrue(ui.depth_view)
        self.assertEqual(ui.render().dtype, np.uint8)
        ui.handle_key(ord('m'))
        self.assertTrue(ui.show_mask)
        self.assertFalse(ui.depth_view)
        ui.handle_key(ord('s'))
        self.assertEqual(sorted(self.output.glob('**/candidates.json')), before)
        self.assertEqual(session.current_candidate, candidate)
        self.assertEqual(self.read_record(ui)['trials'], [])
        for key in [13, ord('1'), ord('4'), ord('5')]:
            ui.handle_key(key)
            self.assertEqual(ui.render().dtype, np.uint8)


if __name__ == '__main__':
    unittest.main()

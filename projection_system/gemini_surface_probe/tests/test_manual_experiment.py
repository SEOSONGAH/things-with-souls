"""Durable randomized experiments without a camera, GUI or simulated listening."""
from copy import deepcopy
import json
from pathlib import Path
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from manual_experiment import ExperimentSession


def measurements():
    return {
        name: {'pixel': [u, 90], 'point_m': [(u - 90) / 100, 0., 1.],
               'normal': [0., 0., -1.], 'depth_valid': True,
               'surface_valid': True, 'normal_valid': True,
               'status': 'ok', 'reason': 'Measured plane',
               'metrics': {'samples': 64}}
        for name, u in (('L', 70), ('C', 90), ('R', 110))
    }


class ManualExperimentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.folder = Path(self.directory.name) / '실험'

    def create(self, **kwargs):
        return ExperimentSession.create(
            self.folder, candidates=kwargs.pop('candidates', measurements()),
            context=kwargs.pop('context', {'snapshot': 'candidates.json', 'frame': 'frame.npz'}),
            **kwargs)

    def read(self):
        return json.loads((self.folder / 'experiment.json').read_text(encoding='utf-8'))

    def record(self, session):
        return session.record_trial(perceived_source='object', object_voice_rating=4, clarity_rating=3)

    def test_balanced_blocks_are_reproducible_without_global_random_mutation(self):
        global_state = random.getstate()
        one = self.create(repetitions=3, seed=123)
        two = ExperimentSession.create(self.folder / 'repeat', candidates=measurements(), context={}, repetitions=3, seed=123)
        self.assertEqual(one.data['order'], two.data['order'])
        self.assertEqual(random.getstate(), global_state)
        self.assertEqual(one.total, 9)
        for start in range(0, one.total, 3):
            self.assertEqual(set(one.data['order'][start:start + 3]), {'L', 'C', 'R'})
        self.assertEqual(one.data['order'].count('L'), 3)
        self.assertEqual(one.data['order'].count('C'), 3)
        self.assertEqual(one.data['order'].count('R'), 3)
        self.assertEqual(one.data['seed'], 123)

    def test_default_random_seed_is_stored_and_replays_identically(self):
        one = self.create()
        self.assertIs(type(one.data['seed']), int)
        replay = ExperimentSession.create(self.folder / 'repeat', candidates=measurements(), context={}, seed=one.data['seed'])
        self.assertEqual(one.data['order'], replay.data['order'])

    def test_snapshot_and_export_copies_cannot_mutate_frozen_measurement(self):
        candidates = measurements()
        context = {'listener': {'position': 'front'}, 'note': '텀블러'}
        expected = deepcopy(candidates)
        session = self.create(candidates=candidates, context=context)
        candidates['L']['point_m'][0] = 999
        candidates['C']['metrics']['samples'] = 0
        context['listener']['position'] = 'elsewhere'
        exported = session.data
        exported['candidates']['R']['normal'][0] = 999
        exported['order'].clear()
        self.assertEqual(session.data['candidates'], expected)
        self.assertEqual(session.data['context']['listener']['position'], 'front')
        self.assertEqual(session.total, 9)
        self.assertEqual(self.read()['candidates'], expected)

    def test_invalid_depth_and_normal_are_kept_without_neighbor_substitution(self):
        candidates = measurements()
        candidates['C'].update(point_m=None, normal=None, depth_valid=False,
                               surface_valid=False, normal_valid=False,
                               status='missing_depth', reason='No depth at exact pixel.')
        session = self.create(candidates=candidates, repetitions=1)
        while session.active:
            self.record(session)
        center = next(trial for trial in self.read()['trials'] if trial['candidate'] == 'C')
        self.assertEqual(center['measurement'], candidates['C'])
        self.assertIsNone(center['measurement']['point_m'])
        self.assertIsNone(center['measurement']['normal'])

    def test_each_trial_is_saved_before_advance_and_full_run_keeps_order(self):
        session = self.create(seed=42)
        scheduled = session.data['order']
        for index in range(9):
            candidate = session.current_candidate
            trial = self.record(session)
            self.assertEqual(trial['candidate'], candidate)
            self.assertEqual(trial['sequence_index'], index)
            self.assertEqual(trial['block'], index // 3 + 1)
            self.assertEqual(trial['measurement'], measurements()[candidate])
            self.assertEqual(trial['speaker_actuation'], 'manual')
            self.assertEqual(trial['status'], 'completed')
            self.assertIsNone(trial['skip_reason'])
            self.assertLessEqual(trial['presented_at'], trial['recorded_at'])
            self.assertEqual(session.current_index, index + 1)
            self.assertEqual(len(self.read()['trials']), index + 1)
        self.assertTrue(session.completed)
        self.assertFalse(session.active)
        self.assertIsNone(session.current_candidate)
        self.assertIsNone(self.read()['pending_trial'])
        self.assertEqual([trial['candidate'] for trial in self.read()['trials']], scheduled)
        final = self.read()
        with self.assertRaises(RuntimeError):
            self.record(session)
        with self.assertRaises(RuntimeError):
            session.skip_trial()
        self.assertFalse(session.abort())
        self.assertEqual(final, self.read())

    def test_skips_are_separate_from_completed_listening_ratings(self):
        session = self.create(repetitions=1)
        current = session.current_candidate
        trial = session.skip_trial()
        self.assertEqual(trial['candidate'], current)
        self.assertEqual(trial['status'], 'skipped')
        self.assertEqual(trial['skip_reason'], 'aiming_failed')
        self.assertIsNone(trial['perceived_source'])
        self.assertIsNone(trial['object_voice_rating'])
        self.assertIsNone(trial['clarity_rating'])
        self.assertEqual(trial['measurement'], measurements()[current])
        self.record(session)
        session.skip_trial('object_moved')
        self.assertTrue(session.completed)
        self.assertEqual([trial['status'] for trial in self.read()['trials']], ['skipped', 'completed', 'skipped'])

    def test_abort_preserves_partial_results_and_unrated_pending_presentation(self):
        session = self.create()
        self.record(session)
        pending = session.data['pending_trial']
        self.assertTrue(session.abort('window_closed', status='interrupted'))
        self.assertFalse(session.active)
        self.assertFalse(session.completed)
        self.assertEqual(session.current_index, 1)
        saved = self.read()
        self.assertEqual(saved['status'], 'interrupted')
        self.assertEqual(saved['end_reason'], 'window_closed')
        self.assertEqual(saved['pending_trial'], pending)
        self.assertEqual(len(saved['trials']), 1)
        self.assertIsNotNone(saved['ended_at'])
        self.assertFalse(session.abort())
        self.assertEqual(saved, self.read())

    def test_failed_trial_commit_leaves_previous_file_and_candidate_unchanged(self):
        session = self.create()
        self.record(session)
        before_memory = session.to_dict()
        before_file = (self.folder / 'experiment.json').read_bytes()
        with patch('manual_experiment.os.replace', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                self.record(session)
        self.assertEqual(session.to_dict(), before_memory)
        self.assertEqual((self.folder / 'experiment.json').read_bytes(), before_file)
        self.assertEqual(list(self.folder.glob('.experiment-*.tmp')), [])
        retried = self.record(session)
        self.assertEqual(retried['candidate'], before_memory['pending_trial']['candidate'])
        self.assertEqual(len(self.read()['trials']), 2)

    def test_failed_abort_is_retryable_and_does_not_report_ended(self):
        session = self.create()
        before = self.read()
        with patch('manual_experiment.os.replace', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                session.abort()
        self.assertTrue(session.active)
        self.assertEqual(session.data, before)
        self.assertEqual(self.read(), before)
        session.abort()
        self.assertEqual(self.read()['status'], 'aborted')

    def test_existing_session_cannot_be_overwritten_and_failed_create_cleans_up(self):
        session = self.create()
        original = self.read()
        with self.assertRaises(FileExistsError):
            self.create(seed=1)
        self.assertEqual(self.read(), original)
        self.assertEqual(list(self.folder.glob('.experiment-*.tmp')), [])
        with patch('manual_experiment.os.replace', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                ExperimentSession.create(self.folder / 'failed', candidates=measurements(), context={})
        self.assertFalse((self.folder / 'failed' / 'experiment.json').exists())
        self.assertEqual(list((self.folder / 'failed').iterdir()), [])
        self.assertTrue(session.active)

    def test_invalid_rating_does_not_change_trial_or_file(self):
        session = self.create()
        original = self.read()
        values = [0, 6, True, False, 2.0, '3', None]
        for value in values:
            for field in ('object_voice_rating', 'clarity_rating'):
                kwargs = {'perceived_source': 'object', 'object_voice_rating': 3, 'clarity_rating': 3}
                kwargs[field] = value
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    session.record_trial(**kwargs)
        with self.assertRaises(ValueError):
            session.record_trial(perceived_source='unknown', object_voice_rating=3, clarity_rating=3)
        with self.assertRaises(ValueError):
            session.skip_trial(' ')
        with self.assertRaises(ValueError):
            session.abort(status='completed')
        self.assertEqual(session.data, original)
        self.assertEqual(self.read(), original)

    def test_invalid_configuration_and_nonfinite_measurements_fail_before_writing(self):
        for repetitions in (0, -1, 31, True, 2.0, '3'):
            with self.subTest(repetitions=repetitions), self.assertRaises(ValueError):
                self.create(repetitions=repetitions)
        for seed in (True, 3.0, '3'):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                self.create(seed=seed)
        missing = measurements()
        del missing['C']
        invalid_pixel = measurements()
        invalid_pixel['L']['pixel'] = [True, 0]
        nonfinite = measurements()
        nonfinite['L']['point_m'][0] = float('nan')
        for candidates in (missing, invalid_pixel, nonfinite):
            with self.assertRaises(ValueError):
                self.create(candidates=candidates)
        self.assertFalse(self.folder.exists())


if __name__ == '__main__':
    unittest.main()

"""Portable hardware settings and supervised setup transitions without devices."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scenario_setup as ss
from projection_calibrate import fit_calibration
from projection_surface import default_surface_settings
from projection_surface_editor import make_profile
from scenario_project import new_project, save_project, load_project, ScenarioProjectError
import numpy as np


class ScenarioSetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project_path = self.root / 'project' / 'project.json'
        self.calibration = fit_calibration([[100, 80], [500, 80], [500, 400], [100, 400]],
                                           [640, 480], [1920, 1080])

    def source(self, name='source.json', data=None):
        path = self.root / name
        path.write_text(json.dumps(data or self.calibration), encoding='utf-8')
        return path

    def child(self):
        child = Mock()
        child.poll.return_value = None
        child.wait.side_effect = lambda timeout: setattr(child.poll, 'return_value', 0) or 0
        return child

    def test_old_project_gets_independent_defaults_without_mutating_it(self):
        project = new_project()
        first, second = ss.get_setup(project), ss.get_setup(project)
        self.assertEqual(first['imgsz'], 960)
        self.assertIsNone(first['display_index'])
        first['marker_box'][0] = .2
        self.assertEqual(second['marker_box'][0], .15)
        self.assertNotIn('projection_setup', project)

    def test_settings_and_embedded_warp_survive_project_roundtrip(self):
        setup = ss.default_setup()
        setup.update(display_index=3, device_index=1, camera_width=640, fps=15, imgsz=640,
                     confidence=.35, recognition_model='standard', margin_px=7)
        profile = make_profile(default_surface_settings(np.ones((1080, 1920), dtype=bool)),
                               1920, 1080, self.calibration)
        setup['role_profiles']['plant'] = profile
        project = new_project()
        project['projection_setup'] = setup
        save_project(project, self.project_path)
        restored = ss.get_setup(load_project(self.project_path))
        self.assertEqual(restored, setup)
        self.assertNotIn('physical_alignment_verified', restored)

    def test_bad_settings_rejected_before_saved_project_is_replaced(self):
        project = new_project()
        save_project(project, self.project_path)
        original = self.project_path.read_bytes()
        invalid = ({'imgsz': 650}, {'confidence': float('nan')}, {'fps': 0}, {'device_index': True},
                   {'display_index': 0}, {'recognition_model': 'remote'}, {'margin_px': -1},
                   {'marker_box': [.8, .1, .2, .9]}, {'calibration_path': '../outside.json'},
                   {'calibration_path': 'C:/external.json'}, {'calibration_path': 'setup/CON.json'},
                   {'role_profiles': {'unknown': {}}}, {'physical_alignment_verified': True})
        for values in invalid:
            with self.subTest(values=values):
                project['projection_setup'] = values
                with self.assertRaises(ScenarioProjectError):
                    save_project(project, self.project_path)
                self.assertEqual(self.project_path.read_bytes(), original)

    def test_import_is_portable_preserves_source_and_backs_up_replacement(self):
        source = self.source()
        before = source.read_bytes()
        relative = ss.import_calibration(source, self.project_path)
        self.assertEqual(relative, 'setup/calibration.json')
        destination = ss.calibration_path(self.project_path, ss.default_setup())
        self.assertEqual(destination.read_bytes(), before)
        self.assertEqual(source.read_bytes(), before)
        changed = deepcopy(self.calibration)
        changed['created_at'] = 'second calibration'
        newer = self.source('newer.json', changed)
        ss.import_calibration(newer, self.project_path)
        backups = list((destination.parent / 'backups').glob('*.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), before)
        self.assertEqual(destination.read_bytes(), newer.read_bytes())
        ss.import_calibration(destination, self.project_path)
        self.assertEqual(len(list((destination.parent / 'backups').glob('*.json'))), 1)

    def test_invalid_import_leaves_existing_calibration_untouched(self):
        source = self.source()
        ss.import_calibration(source, self.project_path)
        destination = ss.calibration_path(self.project_path, ss.default_setup())
        original = destination.read_bytes()
        bad = self.source('bad.json', {'bad': 'calibration'})
        with self.assertRaises(ValueError):
            ss.import_calibration(bad, self.project_path)
        self.assertEqual(destination.read_bytes(), original)

    def test_worker_command_shares_every_device_and_recognition_setting(self):
        setup = ss.default_setup()
        setup.update(display_index=3, device_index=2, camera_width=640, fps=15, imgsz=1280,
                     confidence=.35, recognition_model='standard', margin_px=8,
                     marker_box=[.2, .25, .8, .75], local_affine=True)
        worker = ss.SetupProcess(self.project_path)
        child = self.child()
        with patch.object(ss.subprocess, 'Popen', return_value=child) as launch:
            worker.start('calibrate', setup)
            command = launch.call_args.args[0]
            self.assertEqual(command[3], 'calibrate')
            for flag, value in (('--display', '3'), ('--device-index', '2'), ('--width', '640'),
                                ('--fps', '15'), ('--imgsz', '1280'), ('--confidence', '0.35'),
                                ('--recognition-model', 'standard'), ('--margin-px', '8')):
                self.assertEqual(command[command.index(flag) + 1], value)
            self.assertEqual(command[command.index('--marker-box') + 1:command.index('--marker-box') + 5],
                             ['0.2', '0.25', '0.8', '0.75'])
            self.assertIn('--overwrite', command)
            self.assertIn('--local-affine', command)
            self.assertEqual(command[command.index('--calibration') + 1],
                             str(ss.calibration_path(self.project_path, setup)))
            self.assertNotIn('gui', command)
            self.assertTrue(worker.active)
            self.assertIsNone(worker.poll())
            worker.stop()

    def test_calibration_success_requires_new_valid_file_not_only_exit_zero(self):
        ss.import_calibration(self.source(), self.project_path)
        for replacement, expected in ((None, False), ({'bad': True}, False),
                                      ({**self.calibration, 'created_at': 'new'}, True)):
            with self.subTest(replacement=replacement):
                ss.import_calibration(self.source(), self.project_path)
                worker, child = ss.SetupProcess(self.project_path), self.child()
                with patch.object(ss.subprocess, 'Popen', return_value=child):
                    worker.start('calibrate', ss.default_setup())
                    if replacement is not None:
                        destination = ss.calibration_path(self.project_path, ss.default_setup())
                        destination.write_text(json.dumps(replacement), encoding='utf-8')
                    child.poll.return_value = 0
                    result = worker.poll()
                self.assertEqual(result['calibration_saved'], expected)
                self.assertFalse(worker.active)
                self.assertIsNone(worker.poll())

    def test_stop_uses_only_owned_signal_and_does_not_mark_cancelled_stage_verified(self):
        worker, child = ss.SetupProcess(self.project_path), self.child()
        unrelated = self.root / 'unrelated'
        unrelated.write_text('keep', encoding='utf-8')
        with patch.object(ss.subprocess, 'Popen', return_value=child):
            worker.start('layout', ss.default_setup())
            result = worker.stop()
        self.assertTrue(worker.stop_file.is_file())
        self.assertTrue(result['stopped'])
        self.assertFalse(result['calibration_saved'])
        self.assertEqual(unrelated.read_text(), 'keep')
        self.assertIsNone(worker._log_handle)

    def test_owned_tree_cleanup_when_worker_ignores_stop_signal(self):
        worker, child = ss.SetupProcess(self.project_path), self.child()
        child.wait.side_effect = subprocess.TimeoutExpired('owned-worker', 5)
        def stopped(owned):
            self.assertIs(owned, child)
            child.poll.return_value = 1
        with patch.object(ss.subprocess, 'Popen', return_value=child), \
                patch('projector_test.OwnedProcesses.stop_tree', side_effect=stopped) as cleanup:
            worker.start('layout', ss.default_setup())
            result = worker.stop()
        cleanup.assert_called_once_with(child)
        self.assertTrue(result['stopped'])
        self.assertFalse(worker.active)

    def test_failure_to_launch_releases_log_and_cannot_report_completion(self):
        worker = ss.SetupProcess(self.project_path)
        with patch.object(ss.subprocess, 'Popen', side_effect=OSError('launch failed')):
            with self.assertRaises(OSError):
                worker.start('layout', ss.default_setup())
        self.assertFalse(worker.active)
        self.assertIsNone(worker._log_handle)
        self.assertIsNone(worker.poll())


if __name__ == '__main__':
    unittest.main()

"""The two launchers share project settings without opening a GUI or hardware."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import projector_test


class UnifiedEntryTests(unittest.TestCase):
    def test_default_and_scenarios_open_same_workbench_without_default_overrides(self):
        for argv in ([], ['gui'], ['scenarios']):
            with self.subTest(argv=argv), patch('scenario_console.main', return_value=7) as workbench, \
                    patch('projector_test.gui') as legacy:
                self.assertEqual(projector_test.main(argv), 7)
                workbench.assert_called_once_with([])
                legacy.assert_not_called()

    def test_only_explicit_settings_and_project_are_forwarded(self):
        project = Path('custom project/project.json').resolve()
        calibration = Path('old calibration.json').resolve()
        argv = ['gui', '--project', str(project), '--display=3', '--calibration', str(calibration),
                '--device-index', '1', '--width=640', '--fps', '15', '--imgsz', '960',
                '--confidence=.35', '--recognition-model', 'standard', '--margin-px', '5']
        expected = ['--project', str(project), '--display', '3', '--calibration', str(calibration),
                    '--device-index', '1', '--width', '640', '--fps', '15', '--imgsz', '960',
                    '--confidence', '0.35', '--recognition-model', 'standard', '--margin-px', '5']
        with patch('scenario_console.main', return_value=0) as workbench:
            self.assertEqual(projector_test.main(argv), 0)
            workbench.assert_called_once_with(expected)

    def test_one_override_does_not_replace_other_saved_settings(self):
        with patch('scenario_console.main', return_value=0) as workbench:
            projector_test.main(['--display', '2'])
            workbench.assert_called_once_with(['--display', '2'])

    def test_legacy_screen_remains_explicitly_available(self):
        with patch('projector_test.gui', return_value=4) as legacy, \
                patch('scenario_console.main') as workbench:
            self.assertEqual(projector_test.main(['legacy-gui']), 4)
            self.assertEqual(legacy.call_args.args[0].mode, 'legacy-gui')
            workbench.assert_not_called()

    def test_legacy_screen_still_loads_its_saved_content_preferences(self):
        args = projector_test.parse_args(['legacy-gui'])
        with patch('projection_preferences.load_preferences', return_value='saved') as read:
            self.assertEqual(projector_test.initial_content_settings(args), 'saved')
            read.assert_called_once()

    def test_worker_modes_never_route_through_the_unified_gui(self):
        for mode, method in (('camera', 'run_camera_session'), ('recognize', 'run_recognition_session'),
                             ('calibrate', 'run_pair'), ('project', 'run_pair'), ('surface', 'run_pair'),
                             ('check', 'check_environment')):
            with self.subTest(mode=mode), patch('projector_test.' + method, return_value=0) as worker, \
                    patch('scenario_console.main') as workbench:
                self.assertEqual(projector_test.main([mode]), 0)
                worker.assert_called_once()
                workbench.assert_not_called()


if __name__ == '__main__':
    unittest.main()

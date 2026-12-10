"""Standalone workflow contracts: no hardware or app windows are opened."""
import json
import io
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from projection_calibrate import fit_calibration
from projector_test import (OwnedProcesses, build_commands, build_recognition_command,
                            parse_args, run_camera_session, run_recognition_session, wait_ready,
                            StageTransition, following_stage, RECOGNITION_MODELS,
                            initial_content_settings, STAGE_GUIDES)
from app import parse_args as app_args


class StandaloneWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.display = SimpleNamespace(index=2, width=1920, height=1080)
        self.calibration = self.folder / 'calibration.json'
        self.ready, self.stop = self.folder / 'ready.json', self.folder / 'stop'

    def args(self, mode, *extra):
        return parse_args([mode, '--calibration', str(self.calibration), *extra])

    def save_calibration(self, size=(1920, 1080)):
        data = fit_calibration([[100, 80], [500, 80], [500, 400], [100, 400]], [640, 480], list(size))
        self.calibration.write_text(json.dumps(data), encoding='utf-8')

    def media_library(self):
        paths = {}
        for slot in ('A', 'B'):
            path = self.folder / f'clip_{slot}.png'
            ok, encoded = cv2.imencode('.png', np.full((8, 8, 3), 80, np.uint8))
            self.assertTrue(ok)
            encoded.tofile(str(path))
            paths[slot] = str(path)
        library = self.folder / 'media_library.json'
        library.write_text(json.dumps({'version': 1, 'slots': paths}), encoding='utf-8')
        return library, paths

    def test_standalone_defaults_to_multi_selection_but_can_explicitly_use_single(self):
        self.assertTrue(parse_args([]).multi_object)
        for mode in ('recognize', 'project'):
            with self.subTest(mode=mode):
                self.assertIn('--multi-object', build_recognition_command(self.args(mode), self.stop))
                self.assertNotIn('--multi-object', build_recognition_command(self.args(mode, '--single-object'), self.stop))
        self.assertFalse(app_args(['--projection-mode']).multi_object)

    def test_standalone_broad_default_keeps_app_legacy_model_default(self):
        args = parse_args([])
        self.assertEqual(args.recognition_model, 'broad')
        self.assertEqual(args.confidence, .20)
        self.assertEqual(args.imgsz, 960)
        self.assertEqual(app_args([]).model.name, 'yolo11n-seg.pt')

    def test_surface_session_starts_grid_editor_and_single_object_sender(self):
        self.save_calibration()
        args = self.args('surface', '--recognition-model', 'standard', '--confidence', '.3')
        self.assertFalse(args.multi_object)
        output, camera = build_commands(args, self.display, self.ready, self.stop)
        self.assertIn('--surface-controls', output)
        self.assertEqual(output[output.index('--effect') + 1], 'grid')
        self.assertIn('--projector', output)
        self.assertIn('--project', camera)
        self.assertNotIn('--multi-object', camera)
        self.assertNotIn('--media', output)
        self.assertNotIn('--media-library', camera)
        self.assertEqual(camera[camera.index('--width') + 1], '640')
        self.assertEqual(app_args(camera[1:]).model.name, 'yolo11n-seg.pt')
        self.assertEqual(app_args(camera[1:]).confidence, .3)

    def test_surface_can_explicitly_test_ripple_and_multiple_targets(self):
        self.save_calibration()
        args = self.args('surface', '--effect', 'ripple', '--multi-object')
        output, camera = build_commands(args, self.display, self.ready, self.stop)
        self.assertEqual(output[output.index('--effect') + 1], 'ripple')
        self.assertIn('--multi-object', camera)
        for command in (output, camera):
            self.assertIn('--stop-file', command)

    def test_surface_requires_matching_position_calibration_before_launch(self):
        with patch('projector_test.subprocess.Popen') as child:
            with self.assertRaises(FileNotFoundError):
                build_commands(self.args('surface'), self.display, self.ready, self.stop)
            self.save_calibration((1280, 720))
            with self.assertRaises(ValueError):
                build_commands(self.args('surface'), self.display, self.ready, self.stop)
        child.assert_not_called()

    def test_surface_never_loads_or_rewrites_saved_media_preferences(self):
        prefs = self.folder / 'preferences.json'
        original = b'{"version":1,"effect":"media","media":"missing-eyes.mp4"}'
        prefs.write_bytes(original)
        with patch('projection_preferences.load_preferences') as read, \
                patch('projection_preferences.save_preferences') as write:
            result = initial_content_settings(self.args('surface'), prefs, self.folder)
        self.assertFalse(result.error)
        self.assertIsNone(result.selection)
        self.assertEqual(prefs.read_bytes(), original)
        read.assert_not_called()
        write.assert_not_called()

    def test_surface_effects_are_separate_from_saved_gui_content_choices(self):
        for command in (['gui', '--effect', 'grid'], ['project', '--effect', 'ripple'],
                        ['surface', '--effect', 'media', '--media', 'eyes.mp4'],
                        ['surface', '--media', 'eyes.mp4']):
            with self.subTest(command=command), patch('sys.stderr', new=io.StringIO()), \
                    self.assertRaises(SystemExit):
                parse_args(command)

    def test_recognition_model_and_threshold_reach_camera_in_both_stages(self):
        self.save_calibration()
        for mode in ('recognize', 'project'):
            for model, filename, threshold in (('broad', 'yoloe-26n-seg-pf.pt', '.2'),
                                                ('standard', 'yolo11n-seg.pt', '.35')):
                with self.subTest(mode=mode, model=model):
                    args = self.args(mode, '--recognition-model', model, '--confidence', threshold)
                    output, camera = build_commands(args, self.display, self.ready, self.stop)
                    self.assertEqual(Path(camera[camera.index('--model') + 1]), RECOGNITION_MODELS[model])
                    self.assertEqual(Path(camera[camera.index('--model') + 1]).name, filename)
                    self.assertEqual(float(camera[camera.index('--confidence') + 1]), float(threshold))
                    self.assertNotIn('--confidence', output)
                    self.assertEqual(app_args(camera[1:]).model.name, filename)

    def test_recognition_configuration_rejects_invalid_thresholds_and_models(self):
        for threshold in ('0', '.049', '1.001', 'nan', 'inf', '-inf', 'text'):
            with self.subTest(threshold=threshold), patch('sys.stderr', new=io.StringIO()):
                with self.assertRaises(SystemExit):
                    parse_args(['recognize', f'--confidence={threshold}'])
        for threshold in ('.05', '.1', '.9', '1'):
            self.assertEqual(parse_args(['recognize', '--confidence', threshold]).confidence, float(threshold))
        with patch('sys.stderr', new=io.StringIO()), self.assertRaises(SystemExit):
            parse_args(['recognize', '--recognition-model', 'unsupported'])

    def test_project_passes_identical_library_snapshot_to_camera_and_receiver(self):
        self.save_calibration()
        library, paths = self.media_library()
        args = self.args('project', '--effect', 'media', '--media-library', str(library))
        output, camera = build_commands(args, self.display, self.ready, self.stop)
        for command in (output, camera):
            self.assertEqual(command[command.index('--media-library') + 1], str(library.resolve()))
        # Windows resolve() can normalize directory casing; this contract is
        # that the receiver opens slot A's actual file, not its path spelling.
        self.assertTrue(Path(output[output.index('--media') + 1]).samefile(paths['A']))
        self.assertEqual(camera[camera.index('--project-content-name') + 1], 'clip_A.png')

    def test_recognition_can_assign_registered_slots_without_publishing_or_calibration(self):
        library, _ = self.media_library()
        args = self.args('recognize', '--effect', 'media', '--media-library', str(library))
        output, camera = build_commands(args, self.display, self.ready, self.stop)
        self.assertIn('--blank', output)
        self.assertNotIn('--media-library', output)
        self.assertIn('--media-library', camera)
        self.assertIn('--multi-object', camera)
        self.assertNotIn('--project', camera)

    def test_missing_registered_slot_fails_before_either_child_starts(self):
        library, paths = self.media_library()
        Path(paths['B']).unlink()
        args = self.args('recognize', '--effect', 'media', '--media-library', str(library))
        with patch('projector_test.subprocess.Popen') as child, self.assertRaises(ValueError):
            build_commands(args, self.display, self.ready, self.stop)
        child.assert_not_called()

    def test_missing_and_wrong_resolution_calibrations_fail_before_launch(self):
        with self.assertRaises(FileNotFoundError):
            build_commands(self.args('project'), self.display, self.ready, self.stop)
        self.save_calibration((1280, 720))
        with self.assertRaises(ValueError):
            build_commands(self.args('project'), self.display, self.ready, self.stop)

    def test_project_uses_saved_camera_width_and_native_display_size(self):
        self.save_calibration()
        output, camera = build_commands(self.args('project', '--width', '1280'), self.display, self.ready, self.stop)
        self.assertEqual(output[output.index('--width') + 1], '1920')
        self.assertEqual(camera[camera.index('--width') + 1], '640')
        self.assertIn('--projector', output)
        self.assertIn('--rgb-only', camera)
        self.assertIn('--project', camera)
        self.assertIn('--stop-file', camera)
        self.assertIn('--projection-mode', camera)
        self.assertEqual(camera[camera.index('--project-region') + 1], 'object')
        self.assertEqual(output[output.index('--effect') + 1], 'points')

    def test_calibration_marker_positions_are_identical_for_output_and_capture(self):
        args = self.args('calibrate', '--marker-box', '.4', '.3', '.6', '.7')
        output, camera = build_commands(args, self.display, self.ready, self.stop)
        self.assertEqual(output[output.index('--marker-box') + 1:][:4],
                         camera[camera.index('--marker-box') + 1:][:4])
        self.assertIn('--exit-on-save', camera)

    def test_existing_calibration_requires_explicit_overwrite(self):
        self.save_calibration()
        with self.assertRaises(FileExistsError):
            build_commands(self.args('calibrate'), self.display, self.ready, self.stop)
        _, camera = build_commands(self.args('calibrate', '--overwrite'), self.display, self.ready, self.stop)
        self.assertIn('--overwrite', camera)

    def test_recognition_uses_whole_object_and_points_without_sender_or_calibration(self):
        command = build_recognition_command(self.args('recognize'), self.stop)
        self.assertEqual(command[command.index('--project-region') + 1], 'object')
        self.assertEqual(command[command.index('--width') + 1], '1280')
        self.assertEqual(command[command.index('--imgsz') + 1], '960')
        self.assertIn('--projection-mode', command)
        self.assertNotIn('--project', command)
        self.assertNotIn('--calibration', command)

    def test_recognition_pairs_only_blank_output_without_calibration(self):
        output, camera = build_commands(self.args('recognize'), self.display, self.ready, self.stop)
        self.assertIn('--blank', output)
        self.assertNotIn('--calibration', output)
        self.assertNotIn('--projector', output)
        self.assertNotIn('--project', camera)

    def test_recognition_uses_camera_only_when_no_secondary_display_exists(self):
        with patch('projection_display.list_displays', return_value=[]), \
                patch('projector_test.run_camera_session', return_value=0) as camera, \
                patch('projector_test.run_pair') as pair:
            self.assertEqual(run_recognition_session(self.args('recognize')), 0)
        camera.assert_called_once()
        pair.assert_not_called()

    def test_recognition_does_not_choose_between_multiple_external_displays(self):
        with patch('projection_display.list_displays', return_value=[SimpleNamespace(primary=False), SimpleNamespace(primary=False)]), \
                self.assertRaises(ValueError):
            run_recognition_session(self.args('recognize'))

    def test_local_affine_is_explicit_and_applies_only_to_calibration(self):
        _, camera = build_commands(self.args('calibrate', '--local-affine'), self.display, self.ready, self.stop)
        self.assertIn('--local-affine', camera)

    def test_invalid_media_is_rejected_before_any_child_launch(self):
        self.save_calibration()
        missing = self.folder / 'not-provided.mp4'
        args = self.args('project', '--effect', 'media', '--media', str(missing))
        with patch('projector_test.subprocess.Popen') as child, self.assertRaises(ValueError):
            build_commands(args, self.display, self.ready, self.stop)
        child.assert_not_called()

    def test_point_size_and_inset_are_forwarded_to_both_preview_and_output(self):
        self.save_calibration()
        output, camera = build_commands(self.args('project', '--point-radius', '11', '--margin-px', '7'),
                                        self.display, self.ready, self.stop)
        for command in (output, camera):
            self.assertEqual(command[command.index('--point-radius') + 1], '11')
            self.assertEqual(command[command.index('--margin-px') + 1], '7')

    def test_output_readiness_rejects_wrong_display_even_if_resolution_matches(self):
        self.ready.write_text(json.dumps({'width': 1920, 'height': 1080, 'display': {'index': 1}}))
        with self.assertRaises(RuntimeError):
            wait_ready(Mock(poll=Mock(return_value=None)), self.ready, self.stop, self.display)

    def test_camera_is_not_started_when_output_exits_or_user_stops_before_ready(self):
        with self.assertRaises(RuntimeError):
            wait_ready(Mock(poll=Mock(return_value=1)), self.ready, self.stop, self.display)
        self.stop.touch()
        self.assertFalse(wait_ready(Mock(), self.ready, self.stop, self.display))

    def test_cleanup_signals_then_only_terminates_an_unresponsive_owned_child(self):
        manager = OwnedProcesses(self.stop)
        clean, stuck = Mock(), Mock()
        clean.wait.return_value = 0
        stuck.wait.side_effect = [subprocess.TimeoutExpired('owned', 5), 0]
        manager.children = [clean, stuck]
        stuck.poll.return_value = None
        with patch('projector_test.sys.platform', 'linux'):
            manager.close()
        self.assertTrue(self.stop.exists())
        clean.terminate.assert_not_called()
        stuck.terminate.assert_called_once()

    def test_start_explicitly_passes_parent_log_streams_to_the_child(self):
        manager = OwnedProcesses(self.stop)
        with patch('projector_test.subprocess.Popen') as launch:
            child = manager.start(['app.py', '--rgb-only'])
        kwargs = launch.call_args.kwargs
        self.assertIs(kwargs['stdout'], sys.stdout)
        self.assertIs(kwargs['stderr'], sys.stderr)
        self.assertEqual(manager.children, [child])
        self.assertNotIn('shell', kwargs)

    def test_windows_fallback_ends_only_owned_running_pid_tree(self):
        manager = OwnedProcesses(self.stop)
        clean, stuck = Mock(pid=413), Mock(pid=627)
        clean.wait.return_value = 0
        stuck.wait.side_effect = [subprocess.TimeoutExpired('owned', 5), 0]
        stuck.poll.return_value = None
        manager.children = [clean, stuck]
        with patch('projector_test.sys.platform', 'win32'), \
                patch('projector_test.subprocess.run', return_value=Mock(returncode=0)) as taskkill:
            manager.close()
        self.assertTrue(self.stop.exists())
        command = taskkill.call_args.args[0]
        self.assertEqual(command[1:], ['/PID', '627', '/T', '/F'])
        self.assertEqual(taskkill.call_count, 1)
        self.assertEqual(taskkill.call_args.kwargs['timeout'], 5)
        self.assertFalse(taskkill.call_args.kwargs.get('shell', False))
        clean.terminate.assert_not_called()
        stuck.terminate.assert_not_called()

    def test_exited_wrapper_is_never_passed_to_process_tree_fallback(self):
        child = Mock(pid=1234, poll=Mock(return_value=0))
        with patch('projector_test.subprocess.run') as taskkill:
            OwnedProcesses.stop_tree(child)
        taskkill.assert_not_called()

    def test_cleanup_attempts_other_owned_children_after_one_tree_fails(self):
        manager = OwnedProcesses(self.stop)
        first, second = Mock(), Mock()
        for child in (first, second):
            child.wait.side_effect = subprocess.TimeoutExpired('owned', 5)
        manager.children = [first, second]
        with patch.object(manager, 'stop_tree', side_effect=[RuntimeError('failed'), None]) as stop_tree:
            with self.assertRaisesRegex(RuntimeError, 'failed'):
                manager.close()
        self.assertEqual(stop_tree.call_count, 2)

    def test_neutral_alias_preserves_old_sender_configuration(self):
        old = app_args(['--td', '--td-port', '7001', '--td-rate', '7'])
        new = app_args(['--project', '--project-port', '7001', '--project-rate', '7'])
        self.assertEqual((old.td, old.td_port, old.td_rate), (new.td, new.td_port, new.td_rate))

    def test_camera_stop_does_not_depend_on_the_native_startup_call_returning(self):
        args = self.args('camera', '--stop-file', str(self.stop))
        manager = Mock()
        manager.start.return_value.poll.return_value = None
        with patch('projector_test.OwnedProcesses', return_value=manager), \
                patch('projector_test.stopped', side_effect=[False, False, True]), \
                patch('projector_test.time.sleep'), \
                patch('projector_test.ROOT', self.folder):
            self.assertEqual(run_camera_session(args), 0)
        command = manager.start.call_args.args[0]
        self.assertIn('--camera-worker', command)
        manager.close.assert_called_once()


class StageTransitionTests(unittest.TestCase):
    def test_surface_can_transition_back_to_position_calibration(self):
        self.assertEqual(following_stage('surface'), 'calibrate')
        flow = StageTransition()
        launch, stop = Mock(), Mock()
        flow.request('surface', launch=launch, stop=stop)
        launch.assert_called_once_with('surface')
        flow.started('surface')
        flow.request(following_stage('surface'), launch=launch, stop=stop)
        stop.assert_called_once()
        self.assertEqual(flow.finished(0), 'calibrate')
        self.assertIn('P', STAGE_GUIDES['surface']['actions'])
        self.assertIn('사물 왜곡·확산 조절', STAGE_GUIDES['surface']['actions'])
        self.assertIn('영상 모양', STAGE_GUIDES['surface']['next'])

    def test_user_next_request_stops_current_session_without_launching_another(self):
        flow = StageTransition()
        flow.started('recognize')
        launch, stop = Mock(), Mock()
        flow.request('calibrate', launch=launch, stop=stop)
        stop.assert_called_once()
        launch.assert_not_called()
        self.assertTrue(flow.active)
        self.assertEqual(flow.pending, 'calibrate')
        self.assertEqual(flow.finished(0), 'calibrate')
        self.assertFalse(flow.active)

    def test_finishing_without_user_next_request_does_not_start_another_stage(self):
        flow = StageTransition()
        flow.started('calibrate')
        self.assertIsNone(flow.finished(0, calibration_saved=True))

    def test_failed_shutdown_cancels_the_requested_next_stage(self):
        flow = StageTransition()
        flow.started('recognize')
        flow.request('calibrate', launch=Mock(), stop=Mock())
        self.assertIsNone(flow.finished(1))
        self.assertIsNone(flow.pending)

    def test_saved_calibration_is_required_for_a_queued_project_transition(self):
        for saved in (False, True):
            with self.subTest(saved=saved):
                flow = StageTransition()
                flow.started('calibrate')
                flow.request('project', launch=Mock(), stop=Mock())
                self.assertEqual(flow.finished(0, calibration_saved=saved), 'project' if saved else None)

    def test_stop_cancels_queued_transition_even_if_current_session_exits_cleanly(self):
        flow = StageTransition()
        flow.started('recognize')
        flow.request('calibrate', launch=Mock(), stop=Mock())
        flow.cancel()
        self.assertIsNone(flow.finished(0))

    def test_idle_next_request_is_explicit_and_has_no_unneeded_stop(self):
        flow = StageTransition()
        launch, stop = Mock(), Mock()
        flow.request(following_stage(flow.mode), launch=launch, stop=stop)
        launch.assert_called_once_with('recognize')
        stop.assert_not_called()


if __name__ == '__main__':
    unittest.main()

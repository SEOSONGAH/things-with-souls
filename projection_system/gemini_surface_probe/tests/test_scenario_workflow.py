"""Physical setup gates and controller transitions, without cameras or Tk."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scenario_console import ScenarioConsole
from scenario_project import new_project, import_zip, load_project
from scenario_runtime import LiveProjection
from scenario_setup import default_setup
from scenario_workflow import WorkflowReadiness, scene_signature
from scenario_workflow_ui import SetupWorkflowUI
from projection_surface_editor import SurfaceSession, make_profile
from test_projection_render import calibration
from test_scenario_runtime import scene_packet


class WorkflowReadinessTests(unittest.TestCase):
    def ready(self):
        state = WorkflowReadiness()
        state.confirm_layout()
        state.accept_position('calibration-A')
        state.confirm_surface('objects-A')
        state.confirm_roles('objects-A', {'plant': 3, 'calendar': 4})
        return state

    def test_projection_requires_each_physical_confirmation(self):
        state = WorkflowReadiness()
        for complete in (
                lambda: state.confirm_layout(),
                lambda: state.accept_position('calibration-A'),
                lambda: state.confirm_surface('objects-A'),
                lambda: state.confirm_roles('objects-A', {'plant': 3})):
            with self.assertRaises(ValueError):
                state.require_projection('calibration-A', 'objects-A', {'plant': 3})
            complete()
        state.require_projection('calibration-A', 'objects-A', {'plant': 3})

    def test_same_bindings_in_different_order_keep_confirmation(self):
        self.ready().require_projection('calibration-A', 'objects-A', {'calendar': 4, 'plant': 3})

    def test_changed_calibration_expires_all_later_confirmations(self):
        state = self.ready()
        with self.assertRaises(ValueError):
            state.require_projection('calibration-B', 'objects-A', {'plant': 3, 'calendar': 4})
        self.assertTrue(state.layout)
        self.assertIsNone(state.position)
        self.assertIsNone(state.surface)
        self.assertIsNone(state.roles)

    def test_geometry_change_or_missing_target_expires_surface_and_roles(self):
        for geometry in ('objects-B', None):
            with self.subTest(geometry=geometry):
                state = self.ready()
                with self.assertRaises(ValueError):
                    state.require_projection('calibration-A', geometry, {'plant': 3, 'calendar': 4})
                self.assertEqual(state.position, 'calibration-A')
                self.assertIsNone(state.surface)
                self.assertIsNone(state.roles)

    def test_rebinding_requires_new_role_confirmation(self):
        state = self.ready()
        with self.assertRaises(ValueError):
            state.require_projection('calibration-A', 'objects-A', {'plant': 4, 'calendar': 3})
        self.assertEqual(state.surface, 'objects-A')
        self.assertIsNone(state.roles)

    def test_rechecking_layout_does_not_inherit_old_confirmation(self):
        state = self.ready()
        state.confirm_layout()
        self.assertTrue(state.layout)
        self.assertEqual((state.position, state.surface, state.roles), (None, None, None))

    def test_signature_ignores_heartbeat_but_distinguishes_geometry_and_session(self):
        live = LiveProjection()
        packet = scene_packet()
        live.sync_scene(packet)
        original = scene_signature(live)
        heartbeat = deepcopy(packet)
        heartbeat['sequence'] += 1
        heartbeat['sent_at_unix'] += 1
        live.sync_scene(heartbeat)
        self.assertEqual(scene_signature(live), original)
        changed = deepcopy(packet)
        changed['target']['contours'][0]['points'][0] = [.15, .1]
        live.sync_scene(changed)
        self.assertNotEqual(scene_signature(live), original)
        live.sync_scene(scene_packet(session='different-camera-session'))
        self.assertNotEqual(scene_signature(live), original)
        live.sync_scene(None)
        self.assertIsNone(scene_signature(live))


class WorkflowControllerTests(unittest.TestCase):
    def controller(self):
        ui = SetupWorkflowUI()
        ui.readiness = WorkflowReadiness()
        ui._layout_seen = False
        ui._surface_seen = None
        ui._setup_loading = False
        ui._setup_controls = []
        ui._camera_was_active = False
        ui.setup_status = Mock()
        ui._error = Mock()
        ui._stop = Mock()
        ui._stop_live = Mock()
        ui._select_page = Mock()
        ui._persist_profiles = Mock()
        ui._persist_setup = Mock(return_value=default_setup())
        ui._position_fingerprint = Mock(return_value='calibration-A')
        ui.position_tab, ui.warp_tab, ui.connection_tab, ui.rehearsal_tab = object(), object(), object(), object()
        ui.setup_process = SimpleNamespace(active=False, poll=Mock(return_value=None), stop=Mock())
        ui.project = new_project()
        ui.project['projection_setup'] = default_setup()
        ui.project_path = Path('unused-project.json')
        ui.root = object()
        ui.runtime = self.live()
        return ui

    @staticmethod
    def live():
        live = LiveProjection()
        live.active = True
        live.width, live.height = 100, 80
        live.calibration = calibration()
        live.sync_scene(scene_packet())
        live._present = Mock()
        return live

    @staticmethod
    def attach_editor(live, *, edited=False):
        model = SurfaceSession(100, 80, live.calibration)
        model.sync(scene_packet(), 1.)
        if edited:
            model.change(3, brightness=.7, quad_uv=[[.1, .12], [.88, .15], [.82, .85], [.15, .88]])
        editor = SimpleNamespace(model=model, settings=model.settings, closed=False, paused=False, close=Mock())
        live._surface_editor = editor
        return editor

    def set_position_ready(self, ui):
        ui.readiness.confirm_layout()
        ui.readiness.accept_position('calibration-A')

    def test_setup_changes_require_a_new_layout_preview(self):
        ui = self.controller()
        ui._layout_seen = True
        self.set_position_ready(ui)
        ui._setup_changed()
        self.assertFalse(ui._layout_seen)
        self.assertFalse(ui.readiness.layout)
        ui._confirm_layout()
        ui._error.assert_called_once()
        self.assertFalse(ui.readiness.layout)

    def test_surface_cannot_be_confirmed_without_viewing_current_objects(self):
        ui = self.controller()
        self.set_position_ready(ui)
        ui._confirm_surface()
        ui._error.assert_called_once()
        self.assertIsNone(ui.readiness.surface)
        ui._select_page.assert_not_called()

    def test_surface_binding_then_role_review_unlocks_same_geometry(self):
        ui = self.controller()
        self.set_position_ready(ui)
        self.attach_editor(ui.runtime, edited=True)
        ui._surface_seen = scene_signature(ui.runtime)
        ui.runtime.close_surface_editor(apply=True)
        ui._confirm_surface()
        ui._error.assert_not_called()
        ui._select_page.assert_called_with(ui.connection_tab)
        ui.runtime.bind('calendar', 3)
        ui._after_role_bind('calendar')
        ui._scenario = Mock(return_value={'cues': [{'kind': 'speech', 'role': 'calendar'}]})
        ui._confirm_roles()
        ui._error.assert_not_called()
        ui._require_workflow()
        self.assertEqual(ui.runtime.profiles['calendar']['brightness'], .7)
        ui._select_page.assert_called_with(ui.rehearsal_tab)

    def test_scene_change_after_confirmation_stops_and_requires_surface_review(self):
        ui = self.controller()
        self.set_position_ready(ui)
        ui.readiness.confirm_surface(scene_signature(ui.runtime))
        ui._surface_seen = ui.readiness.surface
        ui.runtime.sync_scene(scene_packet(session='new-session'))
        ui._workflow_tick()
        ui._stop.assert_called_once()
        self.assertIsNone(ui.readiness.surface)
        self.assertIsNone(ui._surface_seen)

    def test_unapplied_or_cancelled_editor_cannot_unlock_projection(self):
        ui = self.controller()
        self.set_position_ready(ui)
        self.attach_editor(ui.runtime, edited=True)
        ui._surface_seen = scene_signature(ui.runtime)
        ui._confirm_surface()
        self.assertIsNone(ui.readiness.surface)
        ui.runtime.close_surface_editor(apply=False)
        ui._confirm_surface()
        self.assertIsNone(ui.readiness.surface)
        self.assertEqual(ui._error.call_count, 2)

    def test_exited_layout_failure_is_consumed_before_confirmation(self):
        ui = self.controller()
        ui._layout_seen = True
        ui.setup_process.poll.return_value = {'stage': 'layout', 'returncode': 2,
            'stopped': False, 'calibration_saved': False, 'log_path': 'worker.log'}
        ui._confirm_layout()
        self.assertFalse(ui.readiness.layout)
        ui._error.assert_called_once()

    def test_saved_profile_survives_required_untouched_grid_preview_and_binding(self):
        ui = self.controller()
        saved_model = SurfaceSession(100, 80, ui.runtime.calibration)
        saved_model.sync(scene_packet(), 1.)
        saved = saved_model.change(3, brightness=.35,
                                  quad_uv=[[.13, .14], [.89, .18], [.8, .85], [.18, .9]])
        ui.project['projection_setup']['role_profiles']['calendar'] = make_profile(saved, 100, 80, ui.runtime.calibration)
        self.set_position_ready(ui)
        self.attach_editor(ui.runtime)
        ui._surface_seen = scene_signature(ui.runtime)
        ui.runtime.close_surface_editor(apply=True)
        ui._confirm_surface()
        ui.runtime.bind('calendar', 3)
        ui._after_role_bind('calendar')
        self.assertEqual(ui.runtime.profiles['calendar']['quad_uv'], saved['quad_uv'])
        self.assertEqual(ui.runtime.profiles['calendar']['brightness'], .35)
        self.assertIsNone(ui.readiness.surface, 'Restoring a saved warp must require physical review again')

    def test_calibration_success_is_accepted_only_when_new_file_was_saved(self):
        for saved in (False, True):
            with self.subTest(saved=saved):
                ui = self.controller()
                ui.readiness.confirm_layout()
                ui.setup_process.poll.return_value = {'stage': 'calibrate', 'returncode': 0,
                    'calibration_saved': saved, 'log_path': 'worker.log'}
                with patch('scenario_workflow_ui.save_project'):
                    ui._workflow_tick()
                self.assertEqual(ui.readiness.position, 'calibration-A' if saved else None)
                if saved:
                    ui._select_page.assert_called_once_with(ui.warp_tab)
                else:
                    ui._select_page.assert_not_called()

    def test_failed_layout_worker_cannot_be_confirmed(self):
        ui = self.controller()
        ui._layout_seen = True
        ui.setup_process.poll.return_value = {'stage': 'layout', 'returncode': 2,
            'calibration_saved': False, 'log_path': 'worker.log'}
        ui._workflow_tick()
        ui._confirm_layout()
        self.assertFalse(ui.readiness.layout)
        ui._error.assert_called_once()

    def test_overall_stop_closes_surface_output_and_stops_audio(self):
        ui = ScenarioConsole.__new__(ScenarioConsole)
        ui.player, ui.output_var, ui.runtime, ui.status = Mock(), Mock(), Mock(), Mock()
        ui.robot = Mock()
        ui._halt_setup = Mock()
        ui._stop()
        ui.robot.stop.assert_called_once_with()
        ui.player.stop.assert_called_once()
        ui.output_var.set.assert_called_once_with(False)
        ui._halt_setup.assert_called_once()
        ui.runtime.close_surface_editor.assert_called_once_with(apply=False)
        ui.runtime.render.assert_called_once_with({}, enabled=False)

    def test_camera_stop_still_releases_devices_when_profile_save_fails(self):
        ui = ScenarioConsole.__new__(ScenarioConsole)
        ui._stop, ui._halt_setup = Mock(), Mock()
        ui._persist_profiles = Mock(side_effect=OSError('project folder unavailable'))
        ui.runtime = SimpleNamespace(active=True, stop=Mock())
        ui.readiness = WorkflowReadiness()
        ui.readiness.confirm_layout()
        ui.readiness.accept_position('calibration-A')
        ui.readiness.confirm_surface('objects-A')
        ui._surface_seen, ui._camera_was_active = 'objects-A', True
        try:
            ui._stop_live()
        except OSError:
            pass
        ui.runtime.stop.assert_called_once()
        self.assertIsNone(ui.readiness.surface)
        self.assertIsNone(ui._surface_seen)
        self.assertFalse(ui._camera_was_active)

    def test_setup_initialization_preserves_imported_media_and_cue_assignments(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = root / 'media.zip'
            with zipfile.ZipFile(archive, 'w') as handle:
                handle.writestr('intro_02_plant.mp4', b'prepared projection source')
                handle.writestr('intro_02_plant.mp3', b'prepared voice source')
            ui = SetupWorkflowUI()
            ui.project_path = root / 'project' / 'project.json'
            ui.project, _ = import_zip(archive, new_project(), ui.project_path)
            ui.project['projection_setup'] = default_setup()
            before = deepcopy(ui.project)
            originals = {path: path.read_bytes() for path in ui.project_path.parent.rglob('*') if path.is_file()}
            ui._init_workflow({'confidence': .35})
            stored = load_project(ui.project_path)
            self.assertEqual(stored['assets'], before['assets'])
            self.assertEqual(stored['scenarios'], before['scenarios'])
            self.assertEqual(stored['idle'], before['idle'])
            self.assertEqual(stored['projection_setup']['confidence'], .35)
            self.assertFalse(ui.readiness.layout)
            for path, content in originals.items():
                self.assertEqual(path.read_bytes(), content)

    def test_calibration_override_drops_profiles_from_previous_calibration(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ui = SetupWorkflowUI()
            ui.project_path = root / 'project' / 'project.json'
            ui.project = new_project()
            setup = default_setup()
            model = SurfaceSession(100, 80, calibration())
            model.sync(scene_packet(), 1.)
            setup['role_profiles']['calendar'] = make_profile(model.settings[3], 100, 80, calibration())
            ui.project['projection_setup'] = setup
            old = ui.project_path.parent / setup['calibration_path']
            old.parent.mkdir(parents=True)
            old.write_text(json.dumps(calibration()), encoding='utf-8')
            replacement = root / 'replacement.json'
            replacement.write_text(json.dumps(calibration([[.9, 0, .05], [0, .9, .05], [0, 0, 1]])), encoding='utf-8')
            source_bytes = replacement.read_bytes()
            ui._init_workflow({'calibration_source': replacement})
            self.assertEqual(ui.project['projection_setup']['role_profiles'], {})
            self.assertEqual(old.read_bytes(), source_bytes)
            self.assertEqual(replacement.read_bytes(), source_bytes)


if __name__ == '__main__':
    unittest.main()
